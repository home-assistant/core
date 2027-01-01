"""Test KNX entity suggestions generated from building functions."""

from typing import Any

import pytest

from homeassistant.components.knx.project import STORAGE_KEY as KNX_PROJECT_STORAGE_KEY
from homeassistant.components.knx.storage.entity_store_schema import (
    REGISTRY_SCHEMA_FOR_PLATFORM,
)
from homeassistant.components.knx.storage.entity_suggestions.functions import (
    FUNCTION_ENTITIES,
    FUNCTION_POINTS,
    _build_platform_suggestion,
    _build_suggestions,
    _function_roles,
    _role_targets,
)
from homeassistant.const import Platform

from . import KnxEntityGenerator, KnxSuggestionGetter
from .conftest import KNXTestKit

DPT_SWITCH = {"main": 1, "sub": 1}
DPT_STATE = {"main": 1, "sub": 11}
DPT_UP_DOWN = {"main": 1, "sub": 8}
DPT_STEP = {"main": 1, "sub": 7}
DPT_PERCENT = {"main": 5, "sub": 1}
DPT_TEMPERATURE = {"main": 9, "sub": 1}
DPT_HVAC_MODE = {"main": 20, "sub": 102}
DPT_COUNTER = {"main": 5, "sub": 10}
DPT_PERCENT_ANY = {"main": 5, "sub": None}
DPT_BOOLEAN_ANY = {"main": 1, "sub": None}


def _group_address(address: str, dpt: dict[str, int] | None) -> dict[str, Any]:
    return {"name": f"GA {address}", "address": address, "description": "", "dpt": dpt}


def _function(
    name: str, function_type: str, space_id: str, *links: tuple[str, str]
) -> dict[str, Any]:
    return {
        "function_type": function_type,
        "group_addresses": {
            f"ref-{address}": {
                "address": address,
                "name": "",
                "project_uid": None,
                "role": role,
            }
            for address, role in links
        },
        "identifier": name,
        "name": name,
        "project_uid": None,
        "space_id": space_id,
        "usage_text": function_type,
    }


def _space(identifier: str, name: str, spaces: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "Room" if not spaces else "Building",
        "identifier": identifier,
        "name": name,
        "usage_id": None,
        "usage_text": "",
        "number": "",
        "description": "",
        "project_uid": None,
        "devices": [],
        "spaces": spaces,
        "functions": [],
    }


# a user-defined role ETS gives an address added to a function later
_GUID = "f30cc4cb-90f1-4ab7-97c3-c05e02f06137"

TEST_PROJECT: dict[str, Any] = {
    "info": {"xknxproject_version": "3.10.0", "group_address_style": "ThreeLevel"},
    "group_addresses": {
        "1/0/1": _group_address("1/0/1", DPT_SWITCH),
        "1/0/2": _group_address("1/0/2", DPT_SWITCH),
        "1/0/3": _group_address("1/0/3", DPT_PERCENT),
        "1/0/4": _group_address("1/0/4", DPT_PERCENT),
        "2/0/1": _group_address("2/0/1", DPT_UP_DOWN),
        "2/0/2": _group_address("2/0/2", DPT_STEP),
        "2/0/3": _group_address("2/0/3", DPT_PERCENT),
        "2/0/4": _group_address("2/0/4", DPT_BOOLEAN_ANY),
        "3/0/1": _group_address("3/0/1", DPT_TEMPERATURE),
        "3/0/2": _group_address("3/0/2", DPT_TEMPERATURE),
        "3/0/3": _group_address("3/0/3", DPT_PERCENT),
        "3/0/4": _group_address("3/0/4", DPT_HVAC_MODE),
        "3/0/5": _group_address("3/0/5", DPT_SWITCH),
        "3/0/6": _group_address("3/0/6", DPT_TEMPERATURE),
        "4/0/1": _group_address("4/0/1", DPT_SWITCH),
        "4/0/2": _group_address("4/0/2", DPT_STATE),
        "5/0/1": _group_address("5/0/1", DPT_COUNTER),
        "5/0/2": _group_address("5/0/2", DPT_PERCENT_ANY),
        "6/0/1": _group_address("6/0/1", None),
    },
    "devices": {},
    "communication_objects": {},
    "locations": {
        "P-1": _space(
            "P-1",
            "House",
            {
                "P-2": _space("P-2", "Kitchen", {}),
                "P-3": _space("P-3", "Living room", {}),
            },
        )
    },
    "functions": {
        # roles stored in the project
        "F-1": _function(
            "Ceiling",
            "FT-6",
            "P-2",
            ("1/0/1", "SwitchOnOff"),
            ("1/0/2", "InfoOnOff"),
            ("1/0/3", "DimmingValue"),
            ("1/0/4", "InfoDimmingValue"),
        ),
        # roles from the DPTs - the second 5.001 point makes the position ambiguous
        "F-2": _function(
            "Blind", "FT-7", "P-3", ("2/0/1", ""), ("2/0/2", ""), ("2/0/3", "")
        ),
        "F-3": _function(
            "Radiator",
            "FT-9",
            "P-3",
            ("3/0/1", "TempRoom"),
            ("3/0/2", "TempRoomSetpoint"),
            ("3/0/3", "ValvePosition"),
            ("3/0/4", "HVACMode"),
        ),
        "F-4": _function("Socket", "FT-10", "P-2", ("4/0/1", "SwitchOnOff")),
        # without its required setpoint, of a custom type, without addresses
        "F-5": _function("Floor heating", "FT-8", "P-2", ("3/0/1", "TempRoom")),
        "F-6": _function("Scene", "FT-0", "P-2", ("4/0/1", "")),
        "F-7": _function("Empty light", "FT-1", "P-9"),
    },
}


def _com_object(
    address: str,
    write: bool,
    communication: bool = True,
    read: bool | None = None,
    device: str = "1.1.1",
    transmit: bool | None = None,
) -> dict[str, Any]:
    return {
        "device_address": device,
        "group_address_links": [address],
        "flags": {
            "read": not write if read is None else read,
            "write": write,
            "communication": communication,
            "transmit": not write if transmit is None else transmit,
            "update": False,
            "read_on_init": False,
        },
    }


def test_role_targets() -> None:
    """Test every role of an entity resolves to a config key of its platform."""
    for function_type, entity in FUNCTION_ENTITIES.items():
        points = {role for role, _dpt in FUNCTION_POINTS[function_type]}
        targets = _role_targets(function_type)
        assert set(targets) == (set(entity.dpas) | set(entity.roles)) & points
        assert set(entity.required) <= set(targets)
    # a switching valve is only a point of the switching heating
    assert "ValveSwitch" in _role_targets("FT-8")
    assert "ValveSwitch" not in _role_targets("FT-9")


@pytest.mark.parametrize(
    ("function_id", "platform", "registry"),
    [
        pytest.param("F-4", Platform.SWITCH, {"device_class": "outlet"}, id="socket"),
        pytest.param("F-1", Platform.LIGHT, {}, id="light"),
        # a cover with a step address is a blind by itself; nothing tells a
        # shutter from an awning
        pytest.param("F-2", Platform.COVER, {}, id="sun_protection"),
    ],
)
def test_suggested_registry_options(
    function_id: str, platform: Platform, registry: dict[str, str]
) -> None:
    """Test the device class a function type tells is suggested."""
    built = _build_platform_suggestion(
        TEST_PROJECT, TEST_PROJECT["functions"][function_id]
    )
    assert built is not None
    assert built[0] is platform
    assert built[1]["registry"] == registry
    assert REGISTRY_SCHEMA_FOR_PLATFORM[platform](registry) == registry


def test_stored_and_inferred_roles() -> None:
    """Test a stored role is kept and a role is inferred from an unambiguous DPT."""
    function = _function(
        "Light", "FT-6", "P-2", ("1/0/3", ""), ("1/0/1", ""), ("1/0/2", "InfoOnOff")
    )
    roles = _function_roles(TEST_PROJECT, function)
    # 1.001 only fits the free switching point; 5.001 fits two brightness points
    assert roles.addresses == {"InfoOnOff": "1/0/2", "SwitchOnOff": "1/0/1"}
    assert roles.inferred == {"SwitchOnOff"}
    # a role of another type on an address without DPT: nothing is inferred
    function = _function("Socket", "FT-10", "P-2", ("6/0/1", "MoveUpDown"))
    assert _function_roles(TEST_PROJECT, function).addresses == {}
    # a role of another type on an address with a fitting DPT is its purpose: the
    # address is left unmatched, not given a role of this type
    function = _function(
        "Socket", "FT-10", "P-2", ("1/0/2", "InfoOnOff"), ("1/0/1", "ValveSwitch")
    )
    roles = _function_roles(TEST_PROJECT, function)
    assert roles.addresses == {"InfoOnOff": "1/0/2"}
    assert roles.inferred == set()
    # a stored role is the user's statement, also without a DPT
    function = _function("Socket", "FT-10", "P-2", ("6/0/1", "SwitchOnOff"))
    roles = _function_roles(TEST_PROJECT, function)
    assert roles.addresses == {"SwitchOnOff": "6/0/1"}
    assert roles.inferred == set()


def test_ambiguous_dpts_are_not_inferred() -> None:
    """Test a role-less address whose DPT fits several free points stays unmatched."""
    # switching and status are both 1.001
    function = _function("Light", "FT-1", "P-2", ("1/0/1", ""), ("1/0/2", ""))
    assert _function_roles(TEST_PROJECT, function).addresses == {}
    assert _build_platform_suggestion(TEST_PROJECT, function) is None
    # room temperature and setpoint are both 9.001
    function = _function(
        "Radiator",
        "FT-9",
        "P-3",
        ("3/0/1", ""),
        ("3/0/2", ""),
        ("3/0/3", ""),
        ("3/0/4", ""),
    )
    roles = _function_roles(TEST_PROJECT, function)
    assert roles.addresses == {"ValvePosition": "3/0/3", "HVACMode": "3/0/4"}
    assert _build_platform_suggestion(TEST_PROJECT, function) is None
    # blinds and slat position are both 5.001
    function = _function(
        "Blind", "FT-7", "P-3", ("2/0/1", ""), ("2/0/3", ""), ("1/0/3", "")
    )
    assert _function_roles(TEST_PROJECT, function).addresses == {"MoveUpDown": "2/0/1"}
    platform, suggestion, roles_used = _build_platform_suggestion(
        TEST_PROJECT, function
    )
    assert platform is Platform.COVER
    assert suggestion["knx"] == {"ga_up_down": {"write": "2/0/1", "passive": []}}
    assert suggestion["unmatched"] == ["1/0/3", "2/0/3"]
    assert roles_used == {"MoveUpDown": "inferred"}
    # two role-less addresses fitting the one free point
    function = _function(
        "Light", "FT-1", "P-2", ("1/0/2", "InfoOnOff"), ("1/0/1", ""), ("4/0/1", "")
    )
    assert _function_roles(TEST_PROJECT, function).addresses == {"InfoOnOff": "1/0/2"}
    # a bare DPT 1 also fits up/down, but the address of its subtype wins
    function = _function("Blind", "FT-7", "P-3", ("2/0/1", ""), ("2/0/4", ""))
    assert _function_roles(TEST_PROJECT, function).addresses == {"MoveUpDown": "2/0/1"}


# the actuator receives the command and the lock object
_LOCKED = {
    "O-1": _com_object("1/0/1", write=True, device="1.1.1"),
    "O-2": _com_object("2/0/4", write=True, device="1.1.1"),
}


@pytest.mark.parametrize(
    ("name", "function_type", "address", "role", "objects"),
    [
        ("Blind", "FT-7", "2/0/1", "MoveUpDown", {}),
        ("Light", "FT-1", "1/0/1", "SwitchOnOff", _LOCKED),
    ],
)
def test_lock_object_without_a_subtype(
    name: str,
    function_type: str,
    address: str,
    role: str,
    objects: dict[str, Any],
) -> None:
    """Test a lock object of a bare DPT 1 leaves the address of the subtype."""
    project = {**TEST_PROJECT, "communication_objects": objects}
    function = _function(name, function_type, "P-3", (address, _GUID), ("2/0/4", _GUID))
    assert _function_roles(project, function).addresses == {role: address}
    assert _build_platform_suggestion(project, function) is not None


def test_lock_object_beside_a_feedback_only_sent() -> None:
    """Test a lock object of a bare DPT 1 takes no command a feedback leaves."""
    project = {
        **TEST_PROJECT,
        "communication_objects": {
            # the actuator sends its feedback, nothing receives it or the lock
            "O-1": _com_object("1/0/2", write=False, read=False, device="1.1.1"),
        },
    }
    function = _function("Light", "FT-1", "P-2", ("1/0/2", ""), ("2/0/4", ""))
    assert _function_roles(project, function).addresses == {}
    assert _build_platform_suggestion(project, function) is None


def test_status_address_of_a_push_button_feedback() -> None:
    """Test a status address a push button's feedback object receives."""
    project = {
        **TEST_PROJECT,
        "communication_objects": {
            # the actuator switches on 1/0/1 and sends its status on 1/0/2
            "O-1": _com_object("1/0/1", write=True, device="1.1.1"),
            "O-2": _com_object("1/0/2", write=False, device="1.1.1"),
            # the feedback object of a push button receives the status
            "O-3": _com_object("1/0/2", write=True, device="1.1.2"),
        },
    }
    # the push button is no actuator: its feedback doesn't make a command
    function = _function("Light", "FT-1", "P-2", ("1/0/2", ""), ("1/0/1", ""))
    roles = _function_roles(project, function)
    assert roles.addresses == {"SwitchOnOff": "1/0/1", "InfoOnOff": "1/0/2"}
    assert roles.inferred == {"SwitchOnOff", "InfoOnOff"}
    # on the actuator itself, receiving and sending the status contradict
    project["communication_objects"]["O-3"] = _com_object(
        "1/0/2", write=True, device="1.1.1"
    )
    assert _function_roles(project, function).addresses == {"SwitchOnOff": "1/0/1"}


def test_user_defined_roles() -> None:
    """Test a user-defined role (a GUID) is treated like a missing one."""
    project = {
        **TEST_PROJECT,
        "communication_objects": {
            "O-1": _com_object("1/0/1", write=True, device="1.1.1"),
            "O-2": _com_object("1/0/2", write=False, device="1.1.1"),
        },
    }
    function = _function(
        "Light",
        "FT-1",
        "P-2",
        ("1/0/1", _GUID),
        ("1/0/2", "CA2C729C-811A-42D7-B0B7-3E9D34155F77"),
    )
    roles = _function_roles(project, function)
    assert roles.addresses == {"SwitchOnOff": "1/0/1", "InfoOnOff": "1/0/2"}
    assert roles.inferred == {"SwitchOnOff", "InfoOnOff"}
    # a named role of another function type was given another purpose
    function = _function(
        "Light", "FT-1", "P-2", ("1/0/1", ""), ("1/0/2", "InfoDimmingValue")
    )
    assert _function_roles(project, function).addresses == {"SwitchOnOff": "1/0/1"}


def test_roles_from_the_linked_objects() -> None:
    """Test the linked objects decide between a command and a state point."""
    project = {
        **TEST_PROJECT,
        "communication_objects": {
            # a dimming actuator: switching and brightness in, their states out
            "O-1": _com_object("1/0/1", write=True, device="1.1.1"),
            "O-2": _com_object("1/0/2", write=False, device="1.1.1"),
            "O-3": _com_object("1/0/3", write=True, device="1.1.1"),
            "O-4": _com_object("1/0/4", write=False, device="1.1.1"),
            # a push button switching the light, a logic only sending the status
            "O-5": _com_object("1/0/1", write=False, read=False, device="1.1.2"),
            "O-6": _com_object("1/0/2", write=False, device="1.1.3"),
        },
    }
    function = _function(
        "Light",
        "FT-6",
        "P-2",
        ("1/0/1", ""),
        ("1/0/2", ""),
        ("1/0/3", ""),
        ("1/0/4", ""),
    )
    assert _function_roles(project, function).addresses == {
        "SwitchOnOff": "1/0/1",
        "InfoOnOff": "1/0/2",
        "DimmingValue": "1/0/3",
        "InfoDimmingValue": "1/0/4",
    }
    # objects that both receive and send it tell nothing: no guess
    project["communication_objects"]["O-1"] = _com_object(
        "1/0/1", write=True, device="1.1.1", transmit=True
    )
    project["communication_objects"]["O-5"] = _com_object(
        "1/0/1", write=True, device="1.1.2", transmit=True
    )
    assert "SwitchOnOff" not in _function_roles(project, function).addresses
    # a status of DPT 1.011 fits the status point
    project = {
        **TEST_PROJECT,
        "communication_objects": {
            "O-1": _com_object("4/0/1", write=True, device="1.1.1"),
            "O-2": _com_object("4/0/2", write=False, device="1.1.1"),
        },
    }
    function = _function("Socket", "FT-10", "P-2", ("4/0/1", ""), ("4/0/2", ""))
    assert _function_roles(project, function).addresses == {
        "SwitchOnOff": "4/0/1",
        "InfoOnOff": "4/0/2",
    }


def test_sensor_value_rivals_a_state() -> None:
    """Test a value only a sensor sends keeps a state point from being guessed."""
    project = {
        **TEST_PROJECT,
        "communication_objects": {
            # the controller takes the setpoint and sends the current setpoint
            "O-1": _com_object("3/0/2", write=True, device="1.1.1"),
            "O-2": _com_object("3/0/6", write=False, device="1.1.1"),
            # a separate sensor sends the room temperature
            "O-3": _com_object("3/0/1", write=False, device="1.1.9"),
        },
    }
    function = _function(
        "Radiator", "FT-9", "P-3", ("3/0/1", ""), ("3/0/2", ""), ("3/0/6", "")
    )
    # the current setpoint is not taken for the room temperature
    assert _function_roles(project, function).addresses == {"TempRoomSetpoint": "3/0/2"}


def test_status_feedback_of_a_push_button_is_no_command() -> None:
    """Test a status a push button's LED receives doesn't become a command."""
    project = {
        **TEST_PROJECT,
        "communication_objects": {
            # the actuator sends its status without answering reads
            "O-1": _com_object("1/0/2", write=False, read=False, device="1.1.1"),
            # the LED of a push button receives it
            "O-2": _com_object("1/0/2", write=True, device="1.1.2"),
        },
    }
    function = _function("Light", "FT-1", "P-2", ("1/0/2", _GUID))
    assert _function_roles(project, function).addresses == {}
    assert _build_platform_suggestion(project, function) is None
    # an object sending the status and receiving it as well
    project["communication_objects"]["O-1"] = _com_object(
        "1/0/2", write=True, transmit=True, read=False, device="1.1.1"
    )
    assert _function_roles(project, function).addresses == {}
    assert _build_platform_suggestion(project, function) is None


def test_status_feedbacks_of_a_panel_are_no_commands() -> None:
    """Test a panel showing two states of a dimmer doesn't make them commands."""
    project = {
        **TEST_PROJECT,
        "communication_objects": {
            # the dimmer sends its states without answering reads
            "O-1": _com_object("1/0/2", write=False, read=False, device="1.1.1"),
            "O-2": _com_object("1/0/4", write=False, read=False, device="1.1.1"),
            # a panel shows both
            "O-3": _com_object("1/0/2", write=True, device="1.1.2"),
            "O-4": _com_object("1/0/4", write=True, device="1.1.2"),
        },
    }
    function = _function("Light", "FT-6", "P-2", ("1/0/2", _GUID), ("1/0/4", _GUID))
    assert not {"SwitchOnOff", "DimmingValue"} & set(
        _function_roles(project, function).addresses
    )
    assert _build_platform_suggestion(project, function) is None


@pytest.mark.parametrize("switch_role", ["SwitchOnOff", _GUID])
def test_actuator_with_generic_objects(switch_role: str) -> None:
    """Test an actuator whose objects have all flags set, as behind a gateway."""
    project = {
        **TEST_PROJECT,
        "group_addresses": {
            **TEST_PROJECT["group_addresses"],
            "1/0/9": _group_address("1/0/9", {"main": 1, "sub": 11}),
        },
        "communication_objects": {
            # switching and status object: both all flags set
            "O-1": _com_object("1/0/1", write=True, read=True, transmit=True),
            "O-2": _com_object("1/0/9", write=True, read=True, transmit=True),
            # a visualisation shows and switches both
            "O-3": _com_object("1/0/1", write=True, device="1.1.2"),
            "O-4": _com_object("1/0/9", write=True, device="1.1.2"),
        },
    }
    for com_object in ("O-1", "O-2"):
        project["communication_objects"][com_object]["device_address"] = "1.1.1"
    function = _function(
        "Light", "FT-1", "P-2", ("1/0/1", switch_role), ("1/0/9", _GUID)
    )
    assert _function_roles(project, function).addresses == {
        "SwitchOnOff": "1/0/1",
        "InfoOnOff": "1/0/9",
    }
    # a brightness the gateway shows: the switching status tells no command of it
    project["communication_objects"]["O-5"] = _com_object(
        "1/0/4", write=True, read=True, transmit=True, device="1.1.1"
    )
    project["communication_objects"]["O-6"] = _com_object(
        "1/0/4", write=True, device="1.1.2"
    )
    function = _function(
        "Light",
        "FT-6",
        "P-2",
        ("1/0/1", switch_role),
        ("1/0/9", _GUID),
        ("1/0/4", _GUID),
    )
    roles = _function_roles(project, function).addresses
    assert roles["SwitchOnOff"] == "1/0/1"
    assert "DimmingValue" not in roles
    # the gateway only shows the brightness a separate dimmer sends
    project["communication_objects"]["O-5"] = _com_object(
        "1/0/4", write=True, device="1.1.1"
    )
    project["communication_objects"]["O-7"] = _com_object(
        "1/0/4", write=False, read=False, transmit=True, device="1.1.3"
    )
    roles = _function_roles(project, function).addresses
    assert roles["SwitchOnOff"] == "1/0/1"
    assert roles["InfoOnOff"] == "1/0/9"
    assert "DimmingValue" not in roles
    # relative dimming the gateway receives, nothing sends: it tells nothing of
    # the brightness
    project["group_addresses"]["1/0/8"] = _group_address("1/0/8", {"main": 3, "sub": 7})
    project["communication_objects"]["O-8"] = _com_object(
        "1/0/8", write=True, device="1.1.1"
    )
    function = _function(
        "Light",
        "FT-6",
        "P-2",
        ("1/0/1", switch_role),
        ("1/0/9", _GUID),
        ("1/0/4", _GUID),
        ("1/0/8", _GUID),
    )
    roles = _function_roles(project, function).addresses
    assert roles["SwitchOnOff"] == "1/0/1"
    assert "DimmingValue" not in roles


def test_gateway_showing_a_switching_state_is_no_command() -> None:
    """Test a switching state a gateway only receives is no command."""
    project = {
        **TEST_PROJECT,
        "group_addresses": {
            **TEST_PROJECT["group_addresses"],
            "1/0/9": _group_address("1/0/9", {"main": 1, "sub": 11}),
        },
        "communication_objects": {
            # the gateway's status: all flags set
            "O-1": _com_object(
                "1/0/9", write=True, read=True, transmit=True, device="1.1.1"
            ),
            # it shows a switching state another device sends
            "O-2": _com_object("1/0/1", write=True, device="1.1.1"),
            "O-3": _com_object(
                "1/0/1", write=False, read=False, transmit=True, device="1.1.3"
            ),
        },
    }
    function = _function("Light", "FT-1", "P-2", ("1/0/1", _GUID), ("1/0/9", _GUID))
    assert "SwitchOnOff" not in _function_roles(project, function).addresses
    assert _build_platform_suggestion(project, function) is None
    # relative dimming the gateway receives, nothing sends: no actuator of the
    # switching state it shows
    project["group_addresses"]["1/0/8"] = _group_address("1/0/8", {"main": 3, "sub": 7})
    project["communication_objects"]["O-4"] = _com_object(
        "1/0/8", write=True, device="1.1.1"
    )
    function = _function(
        "Light", "FT-6", "P-2", ("1/0/1", _GUID), ("1/0/9", _GUID), ("1/0/8", _GUID)
    )
    assert "SwitchOnOff" not in _function_roles(project, function).addresses
    assert _build_platform_suggestion(project, function) is None


_BRIGHTNESS_STATE = {
    # the dimmer answers reads on its brightness: a known actuator
    "O-6": _com_object("1/0/4", write=False, read=True, transmit=True, device="1.1.4")
}


def _switching_state(read: bool, write: bool = False) -> dict[str, Any]:
    """The dimmer sending its switching state on the gateway's command."""
    return {
        "O-7": _com_object(
            "1/0/1", write=write, read=read, transmit=True, device="1.1.4"
        )
    }


@pytest.mark.parametrize(
    ("objects", "references", "expected"),
    [
        pytest.param(
            {},
            [],
            {"SwitchOnOff": "1/0/1", "InfoOnOff": "1/0/9", "DimmingValue": "1/0/3"},
            id="gateway_command",
        ),
        pytest.param(
            _BRIGHTNESS_STATE,
            [("1/0/4", _GUID)],
            {
                "SwitchOnOff": "1/0/1",
                "InfoOnOff": "1/0/9",
                "DimmingValue": "1/0/3",
                "InfoDimmingValue": "1/0/4",
            },
            id="gateway_command_beside_brightness_state",
        ),
        pytest.param(
            _switching_state(read=False),
            [],
            {"InfoOnOff": "1/0/9", "DimmingValue": "1/0/3"},
            id="dimmer_switching_state",
        ),
        pytest.param(
            _switching_state(read=True),
            [],
            {"InfoOnOff": "1/0/9", "DimmingValue": "1/0/3"},
            id="dimmer_readable_switching_state",
        ),
        pytest.param(
            _BRIGHTNESS_STATE | _switching_state(read=False),
            [("1/0/4", _GUID)],
            {
                "InfoOnOff": "1/0/9",
                "DimmingValue": "1/0/3",
                "InfoDimmingValue": "1/0/4",
            },
            id="known_dimmer_switching_state",
        ),
        pytest.param(
            _BRIGHTNESS_STATE | _switching_state(read=True),
            [("1/0/4", _GUID)],
            {
                "InfoOnOff": "1/0/9",
                "DimmingValue": "1/0/3",
                "InfoDimmingValue": "1/0/4",
            },
            id="known_dimmer_readable_switching_state",
        ),
        pytest.param(
            _BRIGHTNESS_STATE | _switching_state(read=False, write=True),
            [("1/0/4", _GUID)],
            {
                "InfoOnOff": "1/0/9",
                "DimmingValue": "1/0/3",
                "InfoDimmingValue": "1/0/4",
            },
            id="known_dimmer_switching_state_receiving_it",
        ),
        pytest.param(
            _BRIGHTNESS_STATE
            | {
                "O-7": _com_object("1/0/1", write=True, device="1.1.4"),
                "O-8": _com_object(
                    "1/0/1", write=False, read=False, transmit=True, device="1.1.5"
                ),
            },
            [("1/0/4", _GUID)],
            {
                "InfoOnOff": "1/0/9",
                "DimmingValue": "1/0/3",
                "InfoDimmingValue": "1/0/4",
            },
            id="known_dimmer_receiving_what_another_device_sends",
        ),
    ],
)
def test_gateway_beside_a_dimmer(
    objects: dict[str, Any],
    references: list[tuple[str, str]],
    expected: dict[str, str],
) -> None:
    """Test a gateway switching beside a separate dimmer."""
    project = {
        **TEST_PROJECT,
        "group_addresses": {
            **TEST_PROJECT["group_addresses"],
            "1/0/8": _group_address("1/0/8", {"main": 3, "sub": 7}),
            "1/0/9": _group_address("1/0/9", DPT_STATE),
        },
        "communication_objects": {
            # the gateway's switching and status objects: all flags set
            "O-1": _com_object(
                "1/0/1", write=True, read=True, transmit=True, device="1.1.1"
            ),
            "O-2": _com_object(
                "1/0/9", write=True, read=True, transmit=True, device="1.1.1"
            ),
            # a dimmer receives a push button's brightness and relative dimming
            # nothing sends
            "O-3": _com_object("1/0/3", write=True, device="1.1.4"),
            "O-4": _com_object("1/0/8", write=True, device="1.1.4"),
            "O-5": _com_object("1/0/3", write=False, transmit=True, device="1.1.5"),
            **objects,
        },
    }
    function = _function(
        "Light",
        "FT-6",
        "P-2",
        ("1/0/1", _GUID),
        ("1/0/9", _GUID),
        ("1/0/3", _GUID),
        ("1/0/8", _GUID),
        *references,
    )
    assert _function_roles(project, function).addresses == expected
    suggestion = _build_platform_suggestion(project, function)
    assert (suggestion is not None) == ("SwitchOnOff" in expected)


def test_status_answering_reads_only_is_no_command() -> None:
    """Test a status an object answers reads of without transmitting it."""
    project = {
        **TEST_PROJECT,
        "communication_objects": {
            # the actuator's status object answers reads only
            "O-1": _com_object(
                "1/0/2", write=False, read=True, transmit=False, device="1.1.1"
            ),
            # the LED of a push button receives it
            "O-2": _com_object("1/0/2", write=True, device="1.1.2"),
        },
    }
    function = _function("Light", "FT-1", "P-2", ("1/0/2", ""))
    assert "SwitchOnOff" not in _function_roles(project, function).addresses
    assert _build_platform_suggestion(project, function) is None


def test_readable_dimming_command_tells_no_actuator() -> None:
    """Test a push button answering reads of a dimming command is no actuator."""
    project = {
        **TEST_PROJECT,
        "group_addresses": {
            **TEST_PROJECT["group_addresses"],
            "1/0/8": _group_address("1/0/8", {"main": 3, "sub": 7}),
        },
        "communication_objects": {
            # the push button sends relative dimming, answering reads, and shows
            # the switching status
            "O-1": _com_object(
                "1/0/8", write=False, read=True, transmit=True, device="1.1.2"
            ),
            "O-2": _com_object("1/0/2", write=True, device="1.1.2"),
            # the dimmer receives relative dimming and sends its status
            "O-3": _com_object("1/0/8", write=True, device="1.1.1"),
            "O-4": _com_object(
                "1/0/2", write=False, read=False, transmit=True, device="1.1.1"
            ),
        },
    }
    function = _function("Light", "FT-6", "P-2", ("1/0/8", ""), ("1/0/2", ""))
    assert "SwitchOnOff" not in _function_roles(project, function).addresses


def test_feedback_of_a_known_actuator_without_reads() -> None:
    """Test the status of a known actuator not answering reads is a state."""
    project = {
        **TEST_PROJECT,
        "communication_objects": {
            # the dimmer receives switching and brightness, answers reads of its
            # brightness and sends its switching status without answering reads
            "O-1": _com_object("1/0/1", write=True, device="1.1.1"),
            "O-2": _com_object("1/0/3", write=True, device="1.1.1"),
            "O-3": _com_object("1/0/4", write=False, device="1.1.1"),
            "O-4": _com_object(
                "1/0/2", write=False, read=False, transmit=True, device="1.1.1"
            ),
            # the LED of a push button shows the switching status
            "O-5": _com_object("1/0/2", write=True, device="1.1.2"),
        },
    }
    function = _function(
        "Light",
        "FT-6",
        "P-2",
        ("1/0/1", ""),
        ("1/0/2", ""),
        ("1/0/3", ""),
        ("1/0/4", ""),
    )
    assert _function_roles(project, function).addresses == {
        "SwitchOnOff": "1/0/1",
        "InfoOnOff": "1/0/2",
        "DimmingValue": "1/0/3",
        "InfoDimmingValue": "1/0/4",
    }


def test_generic_command_another_device_sends() -> None:
    """Test a gateway's command another device sends without receiving it."""
    project = {
        **TEST_PROJECT,
        "group_addresses": {
            **TEST_PROJECT["group_addresses"],
            "1/0/9": _group_address("1/0/9", {"main": 1, "sub": 11}),
        },
        "communication_objects": {
            # a visualisation with generic objects
            "O-1": _com_object(
                "1/0/1", write=True, read=True, transmit=True, device="1.1.1"
            ),
            "O-2": _com_object(
                "1/0/9", write=True, read=True, transmit=True, device="1.1.1"
            ),
            # an actuator not known by its links sends 1/0/1 as its status
            "O-3": _com_object(
                "1/0/1", write=False, read=False, transmit=True, device="1.1.3"
            ),
        },
    }
    function = _function("Light", "FT-1", "P-2", ("1/0/1", _GUID), ("1/0/9", _GUID))
    assert "SwitchOnOff" not in _function_roles(project, function).addresses
    assert _build_platform_suggestion(project, function) is None


def test_command_object_answering_reads() -> None:
    """Test a command object answering reads is no sender of its command."""
    project = {
        **TEST_PROJECT,
        "communication_objects": {
            "O-1": _com_object("2/0/1", write=True, read=True, transmit=False),
        },
    }
    function = _function("Blind", "FT-7", "P-2", ("2/0/1", ""))
    assert _function_roles(project, function).addresses == {"MoveUpDown": "2/0/1"}


def test_role_of_another_function_type_tells_no_actuator() -> None:
    """Test an address stored with another function type's role is left out."""
    project = {
        **TEST_PROJECT,
        "communication_objects": {
            # the actuator sends its status without answering reads
            "O-1": _com_object("1/0/1", write=True, device="1.1.1"),
            "O-2": _com_object(
                "1/0/2", write=False, read=False, transmit=True, device="1.1.1"
            ),
            # a push button shows the status, answering reads of a valve address
            "O-3": _com_object("1/0/2", write=True, device="1.1.2"),
            "O-4": _com_object(
                "4/0/1", write=False, read=True, transmit=True, device="1.1.2"
            ),
        },
    }
    function = _function(
        "Light", "FT-1", "P-2", ("1/0/2", ""), ("4/0/1", "ValveSwitch")
    )
    assert "SwitchOnOff" not in _function_roles(project, function).addresses
    assert _build_platform_suggestion(project, function) is None


@pytest.mark.parametrize(
    ("stored", "expected"),
    [
        pytest.param(
            ("1/0/2", "InfoOnOff"),
            {"InfoOnOff": "1/0/2", "SwitchOnOff": "1/0/1"},
            id="stored_status",
        ),
        pytest.param(
            ("1/0/1", "SwitchOnOff"),
            {"SwitchOnOff": "1/0/1", "InfoOnOff": "1/0/2"},
            id="stored_command",
        ),
    ],
)
def test_stored_role_tells_the_actuator(
    stored: tuple[str, str], expected: dict[str, str]
) -> None:
    """Test a stored role tells the actuator of a status not answering reads."""
    project = {
        **TEST_PROJECT,
        "communication_objects": {
            "O-1": _com_object("1/0/1", write=True, device="1.1.1"),
            "O-2": _com_object(
                "1/0/2", write=False, read=False, transmit=True, device="1.1.1"
            ),
            # a push button switching and showing the status
            "O-3": _com_object(
                "1/0/1", write=False, read=False, transmit=True, device="1.1.2"
            ),
            "O-4": _com_object("1/0/2", write=True, device="1.1.2"),
        },
    }
    other = next(address for address in ("1/0/1", "1/0/2") if address != stored[0])
    function = _function("Light", "FT-1", "P-2", stored, (other, ""))
    assert _function_roles(project, function).addresses == expected


def test_push_button_toggling_a_stored_command() -> None:
    """Test a push button toggling a stored command is no actuator."""
    project = {
        **TEST_PROJECT,
        "communication_objects": {
            "O-1": _com_object("1/0/1", write=True, device="1.1.1"),
            "O-2": _com_object(
                "1/0/2", write=False, read=True, transmit=True, device="1.1.1"
            ),
            # the push button sends and receives the command, shows the status
            "O-3": _com_object(
                "1/0/1", write=True, read=False, transmit=True, device="1.1.2"
            ),
            "O-4": _com_object("1/0/2", write=True, device="1.1.2"),
        },
    }
    function = _function(
        "Light", "FT-1", "P-2", ("1/0/1", "SwitchOnOff"), ("1/0/2", "")
    )
    assert _function_roles(project, function).addresses == {
        "SwitchOnOff": "1/0/1",
        "InfoOnOff": "1/0/2",
    }


def test_panel_sending_and_receiving_a_temperature_is_no_sensor() -> None:
    """Test a device sending and receiving a temperature is no sensor of it."""
    project = {
        **TEST_PROJECT,
        "communication_objects": {
            "O-1": _com_object("3/0/2", write=True, device="1.1.1"),
            "O-2": _com_object("3/0/1", write=True, device="1.1.1"),
            # a panel sends and receives the temperature on separate objects
            "O-3": _com_object(
                "3/0/1", write=False, read=False, transmit=True, device="1.1.9"
            ),
            "O-4": _com_object("3/0/1", write=True, device="1.1.9"),
        },
    }
    function = _function(
        "Radiator", "FT-9", "P-3", ("3/0/2", "TempRoomSetpoint"), ("3/0/1", "")
    )
    assert "TempRoom" not in _function_roles(project, function).addresses
    assert _build_platform_suggestion(project, function) is None


def test_push_button_with_an_unsent_led_is_no_actuator() -> None:
    """Test a push button receiving a status nothing sends is no actuator."""
    project = {
        **TEST_PROJECT,
        "communication_objects": {
            # the push button switches the actuator and shows a status of its own
            "O-1": _com_object(
                "1/0/1", write=False, read=False, transmit=True, device="1.1.2"
            ),
            "O-2": _com_object("1/0/2", write=True, device="1.1.2"),
            "O-3": _com_object("1/0/1", write=True, device="1.1.1"),
        },
    }
    function = _function("Light", "FT-1", "P-2", ("1/0/1", ""), ("1/0/2", ""))
    assert "SwitchOnOff" not in _function_roles(project, function).addresses
    assert _build_platform_suggestion(project, function) is None


def test_push_button_answering_reads_of_a_stored_command() -> None:
    """Test a stored command a push button answers reads of tells no actuator."""
    project = {
        **TEST_PROJECT,
        "communication_objects": {
            # the actuator receives the command and sends its status
            "O-1": _com_object("1/0/1", write=True, device="1.1.1"),
            "O-2": _com_object(
                "1/0/2", write=False, read=False, transmit=True, device="1.1.1"
            ),
            # the push button sends the command answering reads, shows the status
            "O-3": _com_object(
                "1/0/1", write=False, read=True, transmit=True, device="1.1.2"
            ),
            "O-4": _com_object("1/0/2", write=True, device="1.1.2"),
        },
    }
    function = _function(
        "Light", "FT-1", "P-2", ("1/0/1", "SwitchOnOff"), ("1/0/2", "")
    )
    assert _function_roles(project, function).addresses == {
        "SwitchOnOff": "1/0/1",
        "InfoOnOff": "1/0/2",
    }


def test_alarm_without_a_target_competes() -> None:
    """Test an alarm the function type has no target for keeps a command open."""
    project = {
        **TEST_PROJECT,
        "group_addresses": {
            **TEST_PROJECT["group_addresses"],
            "2/0/9": _group_address("2/0/9", {"main": 1, "sub": None}),
        },
        "communication_objects": {
            # the actuator receives stop and an alarm nothing sends
            "O-1": _com_object("2/0/2", write=True, device="1.1.1"),
            "O-2": _com_object("2/0/9", write=True, device="1.1.1"),
        },
    }
    function = _function(
        "Blind", "FT-7", "P-2", ("2/0/2", "StopStepUpDown"), ("2/0/9", "")
    )
    assert "MoveUpDown" not in _function_roles(project, function).addresses


def test_controller_receiving_the_window_is_no_push_button() -> None:
    """Test a controller switching a valve and receiving the window state."""
    project = {
        **TEST_PROJECT,
        "group_addresses": {
            **TEST_PROJECT["group_addresses"],
            "3/0/7": _group_address("3/0/7", {"main": 1, "sub": 1}),
            "3/0/8": _group_address("3/0/8", {"main": 1, "sub": 19}),
        },
        "communication_objects": {
            # the controller receives the setpoint, the temperature and the window
            # state, and switches the valve
            "O-1": _com_object("3/0/2", write=True, device="1.1.1"),
            "O-2": _com_object("3/0/1", write=True, device="1.1.1"),
            "O-3": _com_object("3/0/8", write=True, device="1.1.1"),
            "O-4": _com_object(
                "3/0/7", write=False, read=False, transmit=True, device="1.1.1"
            ),
            "O-5": _com_object("3/0/7", write=True, device="1.1.3"),
            # a sensor sends the temperature
            "O-6": _com_object(
                "3/0/1", write=False, read=False, transmit=True, device="1.1.9"
            ),
        },
    }
    function = _function(
        "Radiator",
        "FT-8",
        "P-3",
        ("3/0/2", ""),
        ("3/0/1", ""),
        ("3/0/7", ""),
        ("3/0/8", ""),
    )
    roles = _function_roles(project, function).addresses
    assert roles["TempRoomSetpoint"] == "3/0/2"
    assert roles["TempRoom"] == "3/0/1"


@pytest.mark.parametrize("role", ["", _GUID])
@pytest.mark.parametrize(
    ("objects", "addresses"),
    [
        pytest.param({}, ["1/0/2"], id="status"),
        # and a further status nothing in the project sends
        pytest.param(
            {"O-3": _com_object("4/0/2", write=True, device="1.1.9")},
            ["1/0/2", "4/0/2"],
            id="unsent_status",
        ),
    ],
)
def test_unsent_status_does_not_identify_an_actuator(
    role: str, objects: dict[str, Any], addresses: list[str]
) -> None:
    """Test a status nothing sends makes no display an actuator."""
    project = {
        **TEST_PROJECT,
        "group_addresses": {
            **TEST_PROJECT["group_addresses"],
            "4/0/2": _group_address("4/0/2", DPT_STATE),
        },
        "communication_objects": {
            # the actuator sends its status, a visualisation shows it
            "O-1": _com_object(
                "1/0/2", write=False, read=False, transmit=True, device="1.1.1"
            ),
            "O-2": _com_object("1/0/2", write=True, device="1.1.9"),
            **objects,
        },
    }
    function = _function(
        "Light", "FT-1", "P-2", *((address, role) for address in addresses)
    )
    assert "SwitchOnOff" not in _function_roles(project, function).addresses
    assert _build_platform_suggestion(project, function) is None


_STOP = {
    "O-3": _com_object("2/0/2", write=False, read=False, transmit=True, device="1.1.2"),
    "O-4": _com_object("2/0/2", write=True, device="1.1.1"),
}


@pytest.mark.parametrize("role", ["", _GUID])
@pytest.mark.parametrize(
    ("objects", "references", "expected"),
    [
        pytest.param({}, [], {"MoveUpDown": "2/0/1"}, id="push_button_and_actuator"),
        pytest.param(
            _STOP,
            ["2/0/2"],
            {"MoveUpDown": "2/0/1", "StopStepUpDown": "2/0/2"},
            id="move_and_stop_without_feedback",
        ),
        pytest.param(
            {
                "O-5": _com_object(
                    "2/0/1", write=True, read=False, transmit=True, device="1.1.3"
                )
            },
            [],
            {"MoveUpDown": "2/0/1"},
            id="several_push_buttons",
        ),
    ],
)
def test_cover_commands_from_push_buttons(
    role: str,
    objects: dict[str, Any],
    references: list[str],
    expected: dict[str, str],
) -> None:
    """Test a cover command whose DPT fits a single point of the function."""
    project = {
        **TEST_PROJECT,
        "communication_objects": {
            # a push button moves the cover, the actuator receives it
            "O-1": _com_object(
                "2/0/1", write=False, read=False, transmit=True, device="1.1.2"
            ),
            "O-2": _com_object("2/0/1", write=True, device="1.1.1"),
            **objects,
        },
    }
    function = _function(
        "Blind",
        "FT-7",
        "P-2",
        ("2/0/1", role),
        *((address, role) for address in references),
    )
    assert _function_roles(project, function).addresses == expected
    assert _build_platform_suggestion(project, function) is not None


def test_roles_independent_of_the_order() -> None:
    """Test the order of addresses and objects doesn't change the roles."""
    objects = {
        # the controller receives the setpoint and the room temperature, sends its
        # current setpoint and operating mode
        "O-1": _com_object("3/0/2", write=True, device="1.1.1"),
        "O-2": _com_object("3/0/1", write=True, device="1.1.1"),
        "O-3": _com_object("3/0/6", write=False, device="1.1.1"),
        "O-4": _com_object(
            "3/0/4", write=False, read=False, transmit=True, device="1.1.1"
        ),
        # a room operating device sends the temperature and shows the rest
        "O-5": _com_object("3/0/1", write=False, device="1.1.9"),
        "O-6": _com_object("3/0/6", write=True, device="1.1.9"),
        "O-7": _com_object("3/0/4", write=True, device="1.1.9"),
    }
    references = [("3/0/2", _GUID), ("3/0/1", ""), ("3/0/6", ""), ("3/0/4", "")]
    results = [
        _function_roles(
            {**TEST_PROJECT, "communication_objects": dict(object_order)},
            _function("Radiator", "FT-9", "P-3", *reference_order),
        ).addresses
        for object_order in (list(objects.items()), list(objects.items())[::-1])
        for reference_order in (references, references[::-1])
    ]
    assert results[0] == {"TempRoomSetpoint": "3/0/2", "TempRoom": "3/0/1"}
    assert all(result == results[0] for result in results)


_HVAC_MODE = {"main": 20, "sub": 102}


def _controller(**objects: dict[str, Any]) -> dict[str, Any]:
    """A controller receiving the room temperature a sensor sends."""
    return {
        **TEST_PROJECT,
        "group_addresses": {
            **TEST_PROJECT["group_addresses"],
            "3/0/4": _group_address("3/0/4", _HVAC_MODE),
            "1/0/9": _group_address("1/0/9", DPT_STATE),
        },
        "communication_objects": {
            "O-1": _com_object(
                "3/0/1", write=False, read=False, transmit=True, device="1.1.9"
            ),
            "O-2": _com_object("3/0/1", write=True, device="1.1.1"),
            "O-3": _com_object("3/0/2", write=True, device="1.1.1"),
            **objects,
        },
    }


def test_hvac_mode_feedback_received_only_by_a_display() -> None:
    """Test an operating mode the controller doesn't receive is no command."""
    project = _controller(
        # an operating device sends the setpoint
        **{
            "O-4": _com_object(
                "3/0/2", write=True, read=False, transmit=True, device="1.1.5"
            ),
            # a logic module sends an operating mode a display shows
            "O-5": _com_object(
                "3/0/4", write=False, read=False, transmit=True, device="1.1.7"
            ),
            "O-6": _com_object("3/0/4", write=True, device="1.1.8"),
        }
    )
    function = _function(
        "Radiator",
        "FT-9",
        "P-3",
        ("3/0/1", ""),
        ("3/0/2", "TempRoomSetpoint"),
        ("3/0/4", ""),
    )
    assert _function_roles(project, function).addresses == {
        "TempRoomSetpoint": "3/0/2",
        "TempRoom": "3/0/1",
    }


def test_room_temperature_with_generic_valve_gateway() -> None:
    """Test a gateway switching a valve keeps the controller known."""
    project = _controller(
        **{
            "O-4": _com_object(
                "3/0/2", write=True, read=False, transmit=True, device="1.1.5"
            ),
            # a gateway switches the valve, with generic objects
            "O-5": _com_object(
                "1/0/1", write=True, read=True, transmit=True, device="1.1.20"
            ),
            "O-6": _com_object(
                "1/0/9", write=True, read=True, transmit=True, device="1.1.20"
            ),
        }
    )
    function = _function(
        "Radiator",
        "FT-8",
        "P-3",
        ("3/0/1", ""),
        ("3/0/2", "TempRoomSetpoint"),
        ("1/0/1", _GUID),
        ("1/0/9", _GUID),
    )
    roles = _function_roles(project, function).addresses
    assert roles["TempRoomSetpoint"] == "3/0/2"
    assert roles["TempRoom"] == "3/0/1"
    assert _build_platform_suggestion(project, function) is not None


@pytest.mark.parametrize("mode_role", ["", "HVACMode"])
@pytest.mark.parametrize("mode_sender", ["1.1.5", "1.1.9"])
def test_operating_mode_leaves_equal_temperature_sources_open(
    mode_role: str, mode_sender: str
) -> None:
    """Test two temperatures sent alike stay open beside the operating mode."""
    project = _controller(
        # an operating device sends the setpoint, one of them the operating mode
        **{
            "O-4": _com_object(
                "3/0/2", write=False, read=False, transmit=True, device="1.1.5"
            ),
            "O-5": _com_object("3/0/4", write=True, device="1.1.1"),
            "O-6": _com_object(
                "3/0/4", write=False, read=False, transmit=True, device=mode_sender
            ),
        }
    )
    function = _function(
        "Radiator",
        "FT-9",
        "P-3",
        ("3/0/1", ""),
        ("3/0/2", ""),
        ("3/0/4", mode_role),
    )
    # a device sending the operating mode can measure the temperature as well
    assert _function_roles(project, function).addresses == {"HVACMode": "3/0/4"}


@pytest.mark.parametrize(
    ("setpoint_read", "setpoint_write", "room_temperature"),
    [
        pytest.param(False, False, "3/0/1", id="transmitting"),
        pytest.param(True, False, "3/0/1", id="answering_reads"),
        pytest.param(False, True, "3/0/1", id="receiving"),
        pytest.param(True, True, None, id="all_flags"),
    ],
)
def test_operating_device_measuring_and_setting(
    setpoint_read: bool, setpoint_write: bool, room_temperature: str | None
) -> None:
    """Test a room operating device sending the temperature and the setpoint."""
    project = {
        **TEST_PROJECT,
        "communication_objects": {
            # the operating device measures, sets and shows the current setpoint
            "O-1": _com_object(
                "3/0/1", write=False, read=False, transmit=True, device="1.1.2"
            ),
            "O-2": _com_object(
                "3/0/2",
                write=setpoint_write,
                read=setpoint_read,
                transmit=True,
                device="1.1.2",
            ),
            "O-3": _com_object("3/0/6", write=True, device="1.1.2"),
            # the controller receives both, sends its current setpoint
            "O-4": _com_object("3/0/1", write=True, device="1.1.1"),
            "O-5": _com_object("3/0/2", write=True, device="1.1.1"),
            "O-6": _com_object("3/0/6", write=False, device="1.1.1"),
        },
    }
    function = _function(
        "Radiator",
        "FT-9",
        "P-3",
        ("3/0/1", ""),
        ("3/0/2", "TempRoomSetpoint"),
        ("3/0/6", ""),
    )
    roles = _function_roles(project, function).addresses
    # the current setpoint is never the room temperature
    assert roles.get("TempRoom") == room_temperature


def test_stored_status_tells_no_actuator() -> None:
    """Test a stored status nothing sends makes no display an actuator."""
    project = {
        **TEST_PROJECT,
        "communication_objects": {
            # a display shows a stored status nothing sends and the actuator's
            "O-1": _com_object("1/0/1", write=True, device="1.1.9"),
            "O-2": _com_object(
                "1/0/2", write=False, read=False, transmit=True, device="1.1.1"
            ),
            "O-3": _com_object("1/0/2", write=True, device="1.1.9"),
        },
    }
    function = _function(
        "Light", "FT-1", "P-2", ("1/0/1", "InfoOnOff"), ("1/0/2", _GUID)
    )
    assert _function_roles(project, function).addresses == {"InfoOnOff": "1/0/1"}
    assert _build_platform_suggestion(project, function) is None


_SEPARATE_OBJECTS = {
    # a push button sending and receiving the command on two objects
    "O-3": _com_object("1/0/1", write=False, read=False, transmit=True, device="1.1.2"),
    "O-4": _com_object("1/0/1", write=True, device="1.1.2"),
}


@pytest.mark.parametrize(
    ("objects", "references", "expected"),
    [
        pytest.param(
            {
                "O-1": _com_object(
                    "1/0/1", write=True, read=True, transmit=True, device="1.1.1"
                ),
                "O-2": _com_object(
                    "1/0/9", write=True, read=True, transmit=True, device="1.1.1"
                ),
            },
            [("1/0/1", _GUID), ("1/0/9", _GUID)],
            {"SwitchOnOff": "1/0/1", "InfoOnOff": "1/0/9"},
            id="gateway",
        ),
        pytest.param(
            {
                "O-1": _com_object("1/0/1", write=True, device="1.1.1"),
                "O-2": _com_object(
                    "1/0/2", write=False, read=True, transmit=True, device="1.1.1"
                ),
                "O-5": _com_object("1/0/2", write=True, device="1.1.2"),
            },
            [("1/0/1", "SwitchOnOff"), ("1/0/2", "")],
            {"SwitchOnOff": "1/0/1", "InfoOnOff": "1/0/2"},
            id="stored_command",
        ),
    ],
)
def test_push_button_with_separate_objects(
    objects: dict[str, Any],
    references: list[tuple[str, str]],
    expected: dict[str, str],
) -> None:
    """Test a push button sending and receiving a command on separate objects."""
    project = {
        **TEST_PROJECT,
        "group_addresses": {
            **TEST_PROJECT["group_addresses"],
            "1/0/9": _group_address("1/0/9", DPT_STATE),
        },
        "communication_objects": {**objects, **_SEPARATE_OBJECTS},
    }
    function = _function("Light", "FT-1", "P-2", *references)
    assert _function_roles(project, function).addresses == expected


@pytest.mark.parametrize("position_answers_reads", [True, False])
def test_cover_with_position_shown_by_the_push_button(
    position_answers_reads: bool,
) -> None:
    """Test a push button showing the position the actuator sends."""
    project = {
        **TEST_PROJECT,
        "communication_objects": {
            "O-1": _com_object(
                "2/0/1", write=False, read=False, transmit=True, device="1.1.2"
            ),
            "O-2": _com_object("2/0/1", write=True, device="1.1.1"),
            "O-3": _com_object(
                "2/0/2", write=False, read=False, transmit=True, device="1.1.2"
            ),
            "O-4": _com_object("2/0/2", write=True, device="1.1.1"),
            # the actuator sends its position, the push button shows it
            "O-5": _com_object(
                "2/0/3",
                write=False,
                read=position_answers_reads,
                transmit=True,
                device="1.1.1",
            ),
            "O-6": _com_object("2/0/3", write=True, device="1.1.2"),
        },
    }
    function = _function(
        "Blind", "FT-7", "P-2", ("2/0/1", ""), ("2/0/2", ""), ("2/0/3", "")
    )
    roles = _function_roles(project, function).addresses
    assert roles["MoveUpDown"] == "2/0/1"
    assert roles["StopStepUpDown"] == "2/0/2"


@pytest.mark.parametrize("first", ["1/0/1", "4/0/1"])
def test_duplicate_stored_status_tells_no_actuator(first: str) -> None:
    """Test every address stored as a status tells no actuator by being unsent."""
    project = {
        **TEST_PROJECT,
        "group_addresses": {
            **TEST_PROJECT["group_addresses"],
            "4/0/1": _group_address("4/0/1", DPT_SWITCH),
        },
        "communication_objects": {
            # a display shows a stored status nothing sends and the actuator's
            "O-1": _com_object("4/0/1", write=True, device="1.1.9"),
            "O-2": _com_object(
                "1/0/2", write=False, read=False, transmit=True, device="1.1.1"
            ),
            "O-3": _com_object("1/0/2", write=True, device="1.1.9"),
        },
    }
    second = "4/0/1" if first == "1/0/1" else "1/0/1"
    function = _function(
        "Light",
        "FT-1",
        "P-2",
        (first, "InfoOnOff"),
        (second, "InfoOnOff"),
        ("1/0/2", _GUID),
    )
    assert "SwitchOnOff" not in _function_roles(project, function).addresses
    assert _build_platform_suggestion(project, function) is None


def test_cover_push_button_with_separate_objects() -> None:
    """Test a push button moving a cover and receiving it on separate objects."""
    project = {
        **TEST_PROJECT,
        "communication_objects": {
            "O-1": _com_object("2/0/1", write=True, device="1.1.1"),
            "O-2": _com_object(
                "2/0/1", write=False, read=False, transmit=True, device="1.1.2"
            ),
            "O-3": _com_object("2/0/1", write=True, device="1.1.2"),
        },
    }
    function = _function("Blind", "FT-7", "P-2", ("2/0/1", ""))
    assert _function_roles(project, function).addresses == {"MoveUpDown": "2/0/1"}


@pytest.mark.parametrize("setpoint_role", ["TempRoomSetpoint", ""])
def test_operating_device_with_separate_setpoint_objects(setpoint_role: str) -> None:
    """Test a room operating device sending and receiving the setpoint apart."""
    project = _controller(
        **{
            # the operating device measures, sets on two objects and switches the
            # operating mode
            "O-1": _com_object(
                "3/0/1", write=False, read=False, transmit=True, device="1.1.2"
            ),
            "O-4": _com_object(
                "3/0/2", write=False, read=False, transmit=True, device="1.1.2"
            ),
            "O-5": _com_object("3/0/2", write=True, device="1.1.2"),
            "O-6": _com_object(
                "3/0/4", write=False, read=False, transmit=True, device="1.1.2"
            ),
            "O-7": _com_object("3/0/4", write=True, device="1.1.1"),
        }
    )
    function = _function(
        "Radiator",
        "FT-9",
        "P-3",
        ("3/0/1", ""),
        ("3/0/2", setpoint_role),
        ("3/0/4", ""),
    )
    assert _function_roles(project, function).addresses == {
        "TempRoomSetpoint": "3/0/2",
        "HVACMode": "3/0/4",
        "TempRoom": "3/0/1",
    }


def test_push_buttons_command_a_group() -> None:
    """Test a push button sending and receiving a command of a group."""
    project = {
        **TEST_PROJECT,
        "communication_objects": {
            # one push button toggles: it sends the command and receives it
            "O-1": _com_object("1/0/1", write=True, transmit=True, device="1.1.2"),
            # another one only sends it
            "O-4": _com_object("1/0/1", write=False, transmit=True, device="1.1.3"),
            # the actuator receives the command and an absolute value nothing sends
            "O-2": _com_object("1/0/1", write=True, device="1.1.1"),
            "O-3": _com_object("1/0/3", write=True, device="1.1.1"),
        },
    }
    function = _function("Light", "FT-6", "P-2", ("1/0/1", ""), ("1/0/3", ""))
    assert _function_roles(project, function).addresses == {
        "SwitchOnOff": "1/0/1",
        "DimmingValue": "1/0/3",
    }


def test_an_object_sends_on_its_first_link_only() -> None:
    """Test a further group address of a status object is no state of it."""
    status = _com_object("4/0/2", write=False, device="1.1.1")
    # the status object sends on 4/0/2 and only listens to 1/0/2
    status["group_address_links"] = ["4/0/2", "1/0/2"]
    project = {
        **TEST_PROJECT,
        "communication_objects": {
            "O-1": _com_object("1/0/1", write=True, device="1.1.1"),
            "O-2": status,
        },
    }
    function = _function(
        "Light", "FT-1", "P-2", ("1/0/1", "SwitchOnOff"), ("1/0/2", "")
    )
    assert _function_roles(project, function).addresses == {"SwitchOnOff": "1/0/1"}


# the controller's current setpoint, 9.001 as well
_CURRENT_SETPOINT = {"O-4": _com_object("3/0/6", write=False, device="1.1.1")}
# a room operating device: it shows the current setpoint as well
_SHOWN_SETPOINT = {"O-5": _com_object("3/0/6", write=True, device="1.1.9")}
# and the operating mode the controller sends without answering reads
_SHOWN_MODE = {
    "O-6": _com_object("3/0/4", write=False, read=False, transmit=True, device="1.1.1"),
    "O-7": _com_object("3/0/4", write=True, device="1.1.9"),
}


@pytest.mark.parametrize("setpoint_role", ["TempRoomSetpoint", _GUID])
@pytest.mark.parametrize("sensor_answers_reads", [True, False])
@pytest.mark.parametrize(
    ("objects", "references"),
    [
        pytest.param({}, [], id="sensor"),
        pytest.param(_CURRENT_SETPOINT, [("3/0/6", "")], id="current_setpoint"),
        pytest.param(
            _CURRENT_SETPOINT | _SHOWN_SETPOINT,
            [("3/0/6", "")],
            id="operating_device",
        ),
        pytest.param(
            _CURRENT_SETPOINT | _SHOWN_SETPOINT | _SHOWN_MODE,
            [("3/0/6", ""), ("3/0/4", "")],
            id="operating_device_showing_the_mode",
        ),
    ],
)
def test_room_temperature_from_a_sensor(
    sensor_answers_reads: bool,
    objects: dict[str, Any],
    references: list[tuple[str, str]],
    setpoint_role: str,
) -> None:
    """Test a room temperature the controller receives from a sensor."""
    project = {
        **TEST_PROJECT,
        "communication_objects": {
            # the controller receives the setpoint and the room temperature
            "O-1": _com_object("3/0/2", write=True, device="1.1.1"),
            "O-2": _com_object("3/0/1", write=True, device="1.1.1"),
            # a separate sensor sends the room temperature, cyclically or readable
            "O-3": _com_object(
                "3/0/1", write=False, read=sensor_answers_reads, device="1.1.9"
            ),
            **objects,
        },
    }
    function = _function(
        "Radiator", "FT-9", "P-3", ("3/0/2", setpoint_role), ("3/0/1", ""), *references
    )
    # the operating mode the controller sends is no command
    assert _function_roles(project, function).addresses == {
        "TempRoomSetpoint": "3/0/2",
        "TempRoom": "3/0/1",
    }
    platform, suggestion, _roles = _build_platform_suggestion(project, function)
    assert platform is Platform.CLIMATE
    assert suggestion["knx"]["ga_temperature_current"]["state"] == "3/0/1"


@pytest.mark.parametrize(
    ("objects", "references"),
    [
        pytest.param({}, [], id="sensor"),
        pytest.param(
            {
                "O-4": _com_object(
                    "3/0/6", write=False, read=True, transmit=True, device="1.1.1"
                ),
                "O-5": _com_object("3/0/6", write=True, device="1.1.9"),
            },
            [("3/0/6", "")],
            id="operating_device",
        ),
    ],
)
def test_room_temperature_beside_a_generic_setpoint_object(
    objects: dict[str, Any], references: list[tuple[str, str]]
) -> None:
    """Test a stored setpoint on an object with all flags set tells the controller."""
    project = {
        **TEST_PROJECT,
        "communication_objects": {
            # the controller's setpoint object sends and answers reads as well
            "O-1": _com_object(
                "3/0/2", write=True, read=True, transmit=True, device="1.1.1"
            ),
            "O-2": _com_object("3/0/1", write=True, device="1.1.1"),
            # a separate sensor sends the room temperature, answering reads
            "O-3": _com_object("3/0/1", write=False, device="1.1.9"),
            **objects,
        },
    }
    function = _function(
        "Radiator",
        "FT-9",
        "P-3",
        ("3/0/2", "TempRoomSetpoint"),
        ("3/0/1", ""),
        *references,
    )
    assert _function_roles(project, function).addresses == {
        "TempRoomSetpoint": "3/0/2",
        "TempRoom": "3/0/1",
    }


@pytest.mark.parametrize("setpoint_role", ["TempRoomSetpoint", _GUID])
def test_central_setpoint_is_no_room_temperature(setpoint_role: str) -> None:
    """Test a further setpoint of the setpoint object is no measurement."""
    setpoint = _com_object("3/0/2", write=True, device="1.1.1")
    # the setpoint object also receives a central setpoint
    setpoint["group_address_links"] = ["3/0/2", "3/7/0"]
    project = {
        **TEST_PROJECT,
        "group_addresses": {
            **TEST_PROJECT["group_addresses"],
            "3/7/0": _group_address("3/7/0", DPT_TEMPERATURE),
        },
        "communication_objects": {
            "O-1": setpoint,
            # the controller measures the room temperature itself
            "O-2": _com_object("3/0/1", write=False, device="1.1.1"),
            # an operating device sends the central setpoint
            "O-3": _com_object("3/7/0", write=False, device="1.1.5"),
        },
    }
    function = _function(
        "Radiator",
        "FT-9",
        "P-3",
        ("3/0/2", setpoint_role),
        ("3/0/1", ""),
        ("3/7/0", ""),
    )
    assert _function_roles(project, function).addresses == {
        "TempRoomSetpoint": "3/0/2",
        "TempRoom": "3/0/1",
    }


def test_command_address_takes_no_state_point() -> None:
    """Test an address only actuators receive takes no state point by its DPT."""
    project = {
        **TEST_PROJECT,
        "communication_objects": {
            "O-1": _com_object("2/0/1", write=True, device="1.1.1"),
            # the absolute position command: 5.001 like the slat position state
            "O-2": _com_object("1/0/3", write=True, device="1.1.1"),
        },
    }
    function = _function("Blind", "FT-7", "P-3", ("2/0/1", "MoveUpDown"), ("1/0/3", ""))
    assert _function_roles(project, function).addresses == {"MoveUpDown": "2/0/1"}


def test_second_address_of_a_stored_role() -> None:
    """Test a second address stored with a taken role is not given another role."""
    function = _function(
        "Light", "FT-1", "P-2", ("1/0/2", "InfoOnOff"), ("1/0/1", "InfoOnOff")
    )
    # a second status address doesn't become the switching command
    assert _function_roles(TEST_PROJECT, function).addresses == {"InfoOnOff": "1/0/2"}
    assert _build_platform_suggestion(TEST_PROJECT, function) is None


def test_stored_roles_fit_the_selector() -> None:
    """Test a stored role is checked against what its config key accepts."""
    # a status of DPT 1.011 is accepted by the switch address of a light
    function = _function(
        "Light", "FT-1", "P-2", ("1/0/1", "SwitchOnOff"), ("4/0/2", "InfoOnOff")
    )
    _platform, suggestion, _roles = _build_platform_suggestion(TEST_PROJECT, function)
    assert suggestion["knx"] == {
        "ga_switch": {"write": "1/0/1", "state": "4/0/2", "passive": []},
    }
    # a temperature is no switching address
    function = _function(
        "Socket", "FT-10", "P-2", ("3/0/1", "SwitchOnOff"), ("1/0/2", "InfoOnOff")
    )
    assert _function_roles(TEST_PROJECT, function).addresses == {"InfoOnOff": "1/0/2"}
    # the brightness is a percentage (5.001): no count (5.010), no bare DPT 5
    function = _function("Light", "FT-6", "P-2", ("5/0/1", "DimmingValue"))
    assert _function_roles(TEST_PROJECT, function).addresses == {}
    function = _function("Light", "FT-6", "P-2", ("5/0/2", "DimmingValue"))
    assert _function_roles(TEST_PROJECT, function).addresses == {}
    function = _function("Light", "FT-6", "P-2", ("1/0/3", "DimmingValue"))
    assert _function_roles(TEST_PROJECT, function).addresses == {
        "DimmingValue": "1/0/3"
    }
    # inferred roles need the DPT of the function point
    function = _function("Light", "FT-6", "P-2", ("5/0/1", ""), ("1/0/2", "InfoOnOff"))
    assert _function_roles(TEST_PROJECT, function).addresses == {"InfoOnOff": "1/0/2"}


def test_command_roles_need_a_writing_receiver() -> None:
    """Test a group address no linked object writes takes no command role."""
    project = {
        **TEST_PROJECT,
        "communication_objects": {
            # the actuator's status object only transmits 1/0/2
            "O-1": _com_object("1/0/2", write=False),
            "O-2": _com_object("1/0/1", write=True),
        },
    }
    # stored as the command, but nothing receives it
    function = _function("Light", "FT-1", "P-2", ("1/0/2", "SwitchOnOff"))
    assert _function_roles(project, function).addresses == {}
    assert _build_platform_suggestion(project, function) is None
    # without linked objects in the project, the receivers are unknown
    function = _function("Socket", "FT-10", "P-2", ("4/0/1", "SwitchOnOff"))
    assert _function_roles(project, function).addresses == {"SwitchOnOff": "4/0/1"}
    # an object without the communication flag takes no part on the bus
    project["communication_objects"]["O-3"] = _com_object(
        "4/0/1", write=True, communication=False
    )
    assert _function_roles(project, function).addresses == {}


def test_read_back_needs_an_answering_object() -> None:
    """Test a command address is only read back when a linked object answers."""
    project = {
        **TEST_PROJECT,
        "communication_objects": {
            # the controller takes the setpoint, but doesn't answer reads of it
            "O-1": _com_object("3/0/2", write=True, read=False),
            "O-2": _com_object("3/0/4", write=True, read=True),
        },
    }
    _platform, suggestion, _roles = _build_platform_suggestion(
        project, TEST_PROJECT["functions"]["F-3"]
    )
    knx = suggestion["knx"]
    assert knx["target_temperature"]["ga_temperature_target"] == {
        "write": "3/0/2",
        "passive": [],
    }
    assert knx["ga_operation_mode"] == {
        "write": "3/0/4",
        "state": "3/0/4",
        "passive": [],
    }
    # an object answers a read on its first group address only: a further one of it
    # is not read back
    second = _com_object("9/0/9", write=True, read=True)
    second["group_address_links"].append("3/0/4")
    project["communication_objects"] = {"O-2": second}
    _platform, suggestion, _roles = _build_platform_suggestion(
        project, TEST_PROJECT["functions"]["F-3"]
    )
    assert suggestion["knx"]["ga_operation_mode"] == {
        "write": "3/0/4",
        "passive": [],
    }


def test_brightness_feedback_without_brightness_value() -> None:
    """Test a dimmable light without an absolute brightness value still switches."""
    function = _function(
        "Light",
        "FT-6",
        "P-2",
        ("1/0/1", "SwitchOnOff"),
        ("1/0/2", "InfoOnOff"),
        ("1/0/4", "InfoDimmingValue"),
    )
    platform, suggestion, _roles = _build_platform_suggestion(TEST_PROJECT, function)
    assert platform is Platform.LIGHT
    assert suggestion["knx"] == {
        "ga_switch": {"write": "1/0/1", "state": "1/0/2", "passive": []},
    }
    assert suggestion["unmatched"] == ["1/0/4"]


def test_dimmable_light() -> None:
    """Test a dimmable light with switching and brightness."""
    platform, suggestion, roles = _build_platform_suggestion(
        TEST_PROJECT, TEST_PROJECT["functions"]["F-1"]
    )
    assert platform is Platform.LIGHT
    assert suggestion["knx"] == {
        "ga_switch": {"write": "1/0/1", "state": "1/0/2", "passive": []},
        "ga_brightness": {"write": "1/0/3", "state": "1/0/4", "passive": []},
    }
    assert [ga["address"] for ga in suggestion["matched_group_addresses"]] == [
        "1/0/1",
        "1/0/2",
        "1/0/3",
        "1/0/4",
    ]
    assert suggestion["unmatched"] == []
    assert set(roles.values()) == {"stored"}


def test_deprecated_dimmable_light() -> None:
    """Test the value of a deprecated dimmable light is its brightness command."""
    function = _function(
        "Light",
        "FT-2",
        "P-2",
        ("1/0/1", "SwitchOnOff"),
        ("1/0/2", "InfoOnOff"),
        ("1/0/3", "InfoDimmingValue"),
    )
    _platform, suggestion, _roles = _build_platform_suggestion(TEST_PROJECT, function)
    assert suggestion["knx"]["ga_brightness"] == {"write": "1/0/3", "passive": []}


def test_sun_protection() -> None:
    """Test a cover from roles inferred from their DPT."""
    platform, suggestion, roles = _build_platform_suggestion(
        TEST_PROJECT, TEST_PROJECT["functions"]["F-2"]
    )
    assert platform is Platform.COVER
    assert suggestion["knx"]["ga_up_down"]["write"] == "2/0/1"
    assert suggestion["knx"]["ga_step"]["write"] == "2/0/2"
    # blinds or slat position: not guessed
    assert "ga_position_state" not in suggestion["knx"]
    assert suggestion["unmatched"] == ["2/0/3"]
    assert roles == {"MoveUpDown": "inferred", "StopStepUpDown": "inferred"}
    # stored, the position is used
    function = _function(
        "Blind",
        "FT-7",
        "P-3",
        ("2/0/1", "MoveUpDown"),
        ("2/0/3", "CurrentAbsolutePositionBlindsPercentage"),
    )
    _platform, suggestion, _roles = _build_platform_suggestion(TEST_PROJECT, function)
    assert suggestion["knx"]["ga_position_state"]["state"] == "2/0/3"


def test_heating() -> None:
    """Test a climate entity with its setpoint written and read on one address."""
    platform, suggestion, _roles = _build_platform_suggestion(
        TEST_PROJECT, TEST_PROJECT["functions"]["F-3"]
    )
    assert platform is Platform.CLIMATE
    knx = suggestion["knx"]
    assert knx["target_temperature"]["ga_temperature_target"] == {
        "write": "3/0/2",
        "state": "3/0/2",
        "passive": [],
    }
    assert knx["ga_temperature_current"]["state"] == "3/0/1"
    assert knx["ga_operation_mode"] == {
        "write": "3/0/4",
        "state": "3/0/4",
        "passive": [],
    }
    assert knx["ga_valve"]["state"] == "3/0/3"
    # a switching valve tells whether the room is heated
    function = _function(
        "Floor",
        "FT-8",
        "P-2",
        ("3/0/1", "TempRoom"),
        ("3/0/2", "TempRoomSetpoint"),
        ("3/0/5", "ValveSwitch"),
    )
    _platform, suggestion, _roles = _build_platform_suggestion(TEST_PROJECT, function)
    assert suggestion["knx"]["ga_active"]["state"] == "3/0/5"


def test_no_suggestion() -> None:
    """Test functions without an entity."""
    functions = TEST_PROJECT["functions"]
    # the setpoint is required
    assert _build_platform_suggestion(TEST_PROJECT, functions["F-5"]) is None
    # a custom function has no entity
    assert _build_platform_suggestion(TEST_PROJECT, functions["F-6"]) is None
    assert _build_platform_suggestion(TEST_PROJECT, functions["F-7"]) is None
    # a configuration the platform schema rejects
    function = _function("Light", "FT-1", "P-2", ("1/0/1", "InfoOnOff"))
    assert _build_platform_suggestion(TEST_PROJECT, function) is None


def test_repeated_function_names() -> None:
    """Test names used by several functions are prefixed with their space name.

    Functions in different suggested areas keep their name - the area tells
    them apart.
    """
    socket = ("4/0/1", "SwitchOnOff")
    project = {
        **TEST_PROJECT,
        "locations": {
            "P-1": _space(
                "P-1",
                "House",
                {
                    "P-2": _space(
                        "P-2", "Ground floor", {"P-3": _space("P-3", "Kitchen", {})}
                    ),
                    "P-4": _space(
                        "P-4",
                        "First floor",
                        {
                            "P-5": _space("P-5", "Kitchen", {}),
                            "P-6": _space("P-6", "Bath", {}),
                            "P-10": _space(
                                "P-10",
                                "Hall",
                                {
                                    "P-11": _space("P-11", "East", {})
                                    | {"type": "Segment"},
                                    "P-12": _space("P-12", "West", {})
                                    | {"type": "Segment"},
                                    "P-13": _space("P-13", "Board", {})
                                    | {"type": "DistributionBoard"},
                                    # named alike within the room
                                    "P-16": _space(
                                        "P-16",
                                        "North",
                                        {
                                            "P-17": _space("P-17", "Window", {})
                                            | {"type": "Segment"}
                                        },
                                    )
                                    | {"type": "Segment"},
                                    "P-18": _space(
                                        "P-18",
                                        "South",
                                        {
                                            "P-19": _space("P-19", "Window", {})
                                            | {"type": "Segment"}
                                        },
                                    )
                                    | {"type": "Segment"},
                                },
                            )
                            | {"type": "Room"},
                            # makes the segment "East" of "Hall" ambiguous
                            "P-14": _space(
                                "P-14",
                                "Office",
                                {
                                    "P-15": _space("P-15", "East", {})
                                    | {"type": "Segment"}
                                },
                            )
                            | {"type": "Room"},
                        },
                    ),
                },
            )
        },
        "functions": {
            "F-1": _function("Socket", "FT-10", "P-3", socket),
            "F-2": _function("Socket", "FT-10", "P-5", socket),
            "F-3": _function("Socket", "FT-10", "P-6", socket),
            # outside of any known space: nothing to prefix
            "F-4": _function("Socket", "FT-10", "P-9", socket),
            "F-5": _function("Mirror", "FT-10", "P-6", socket),
            # directly on a floor: no area tells them apart
            "F-6": _function("Socket", "FT-10", "P-2", socket),
            "F-7": _function("Socket", "FT-10", "P-4", socket),
            # segments of one room share its area: their names tell them apart
            "F-8": _function("Light", "FT-10", "P-11", socket),
            "F-9": _function("Light", "FT-10", "P-12", socket),
            # without an area, a name used in an area is repeated too
            "F-10": _function("Mirror", "FT-10", "P-4", socket),
            # the room itself: its name is the area name already
            "F-11": _function("Light", "FT-10", "P-10", socket),
            # a distribution board in the room has no area
            "F-12": _function("Light", "FT-10", "P-13", socket),
            "F-13": _function("Blind", "FT-10", "P-17", socket),
            "F-14": _function("Blind", "FT-10", "P-19", socket),
        },
    }
    suggestions = {
        suggestion["id"]: suggestion for suggestion in _build_suggestions(project)
    }
    assert {
        function_id: (suggestion["group_name"], suggestion["suggested_name"])
        for function_id, suggestion in suggestions.items()
    } == {
        "F-1": ("Ground floor / Kitchen", "Socket"),
        "F-2": ("First floor / Kitchen", "Socket"),
        "F-3": ("Bath", "Socket"),
        "F-4": ("", "Socket"),
        "F-5": ("Bath", "Mirror"),
        "F-6": ("Ground floor", "Ground floor Socket"),
        "F-7": ("First floor", "First floor Socket"),
        # the prefix is the segment's own name, not its unique name
        "F-8": ("Hall / East", "East Light"),
        "F-9": ("West", "West Light"),
        "F-10": ("First floor", "First floor Mirror"),
        "F-11": ("Hall", "Light"),
        "F-12": ("Board", "Board Light"),
        # their own names don't tell them apart: their unique names do
        "F-13": ("North / Window", "North / Window Blind"),
        "F-14": ("South / Window", "South / Window Blind"),
    }


async def test_ws_get_entity_suggestions(
    knx: KNXTestKit,
    create_ui_entity: KnxEntityGenerator,
    get_entity_suggestions: KnxSuggestionGetter,
    hass_storage: dict[str, Any],
) -> None:
    """Test the knx/get_entity_suggestions command with functions."""
    hass_storage[KNX_PROJECT_STORAGE_KEY] = {"version": 1, "data": TEST_PROJECT}
    await knx.setup_integration()
    entity = await create_ui_entity(Platform.SWITCH, {"ga_switch": {"write": "4/0/1"}})

    result = await get_entity_suggestions()
    assert result["providers"]["fn"] == {
        "state": "ok",
        "function_types_found": [
            "FT-0",
            "FT-1",
            "FT-10",
            "FT-6",
            "FT-7",
            "FT-8",
            "FT-9",
        ],
    }
    suggestions = {
        suggestion["id"]: suggestion
        for suggestion in result["suggestions"]
        if suggestion["source"] == "fn"
    }
    assert sorted(suggestions) == [
        "fn_F-1",
        "fn_F-2",
        "fn_F-3",
        "fn_F-4",
    ]
    ceiling = suggestions["fn_F-1"]
    assert ceiling["suggested_name"] == "Ceiling"
    # grouped by the room the function is in
    assert ceiling["group_id"] == "P-2"
    assert ceiling["group_name"] == "Kitchen"
    assert ceiling["space_id"] == "P-2"
    assert ceiling["suggested_area"] == {
        "name": "Kitchen",
        "floor": None,
        "area_id": None,
        "floor_id": None,
    }
    assert ceiling["secondary_info"] == "FT-6"
    assert ceiling["platform_options"] == ["light"]
    assert ceiling["metadata"] == {
        "function_type": "FT-6",
        "roles": {
            "SwitchOnOff": "stored",
            "InfoOnOff": "stored",
            "DimmingValue": "stored",
            "InfoDimmingValue": "stored",
        },
    }
    assert ceiling["existing_entity_ids"] == []
    assert suggestions["fn_F-2"]["metadata"]["roles"] == {
        "MoveUpDown": "inferred",
        "StopStepUpDown": "inferred",
    }
    assert suggestions["fn_F-4"]["existing_entity_ids"] == [entity.entity_id]


async def test_ws_get_entity_suggestions_no_project(
    knx: KNXTestKit,
    get_entity_suggestions: KnxSuggestionGetter,
) -> None:
    """Test suggestions without project data."""
    await knx.setup_integration()
    result = await get_entity_suggestions()
    assert result["providers"]["fn"] == {"state": "no_project"}


async def test_ws_get_entity_suggestions_outdated_parser(
    knx: KNXTestKit,
    get_entity_suggestions: KnxSuggestionGetter,
    hass_storage: dict[str, Any],
) -> None:
    """Test suggestions for project data of a parser without functions."""
    project = {
        **{key: value for key, value in TEST_PROJECT.items() if key != "functions"},
        "info": {**TEST_PROJECT["info"], "xknxproject_version": "3.2.0"},
    }
    hass_storage[KNX_PROJECT_STORAGE_KEY] = {"version": 1, "data": project}
    await knx.setup_integration()
    result = await get_entity_suggestions()
    assert result["providers"]["fn"] == {
        "state": "outdated_parser",
        "parser_version": "3.2.0",
    }


async def test_ws_get_entity_suggestions_no_functions(
    knx: KNXTestKit,
    get_entity_suggestions: KnxSuggestionGetter,
    hass_storage: dict[str, Any],
) -> None:
    """Test suggestions for a project without functions."""
    project = {key: value for key, value in TEST_PROJECT.items() if key != "functions"}
    hass_storage[KNX_PROJECT_STORAGE_KEY] = {"version": 1, "data": project}
    await knx.setup_integration()
    result = await get_entity_suggestions()
    assert result["providers"]["fn"] == {"state": "no_functions"}
    assert all(s["source"] != "fn" for s in result["suggestions"])


def test_room_temperature_only_a_sensor_sends() -> None:
    """Test a room temperature no linked object receives beside a stored setpoint."""
    project = {
        **TEST_PROJECT,
        "communication_objects": {
            # the controller receives the setpoint
            "O-1": _com_object("3/0/2", write=True, device="1.1.1"),
            # a sensor sends the room temperature, no object in the project receives it
            "O-2": _com_object("3/0/1", write=False, device="1.1.5"),
        },
    }
    function = _function(
        "Heating", "FT-9", "P-2", ("3/0/2", "TempRoomSetpoint"), ("3/0/1", "")
    )
    roles = _function_roles(project, function)
    assert roles.addresses == {"TempRoomSetpoint": "3/0/2", "TempRoom": "3/0/1"}
    assert _build_platform_suggestion(project, function) is not None


def test_valve_position_only_a_heating_actuator_sends() -> None:
    """Test a valve position no object of the function receives."""
    project = {
        **TEST_PROJECT,
        "communication_objects": {
            # a sensor sends the room temperature to the controller
            "O-1": _com_object("3/0/1", write=False, device="1.1.5"),
            "O-2": _com_object("3/0/1", write=True, device="1.1.1"),
            "O-3": _com_object("3/0/2", write=True, device="1.1.1"),
            # a heating actuator sends its valve position
            "O-4": _com_object("3/0/3", write=False, device="1.1.9"),
        },
    }
    function = _function(
        "Heating",
        "FT-9",
        "P-2",
        ("3/0/1", "TempRoom"),
        ("3/0/2", "TempRoomSetpoint"),
        ("3/0/3", ""),
    )
    assert _function_roles(project, function).addresses == {
        "TempRoom": "3/0/1",
        "TempRoomSetpoint": "3/0/2",
        "ValvePosition": "3/0/3",
    }
    assert _build_platform_suggestion(project, function) is not None


def test_setpoint_from_a_room_operating_device() -> None:
    """Test a setpoint an operating device sends beside a stored room temperature."""
    project = {
        **TEST_PROJECT,
        "communication_objects": {
            # a sensor sends the room temperature to the controller
            "O-1": _com_object("3/0/1", write=False, device="1.1.5"),
            "O-2": _com_object("3/0/1", write=True, device="1.1.1"),
            # an operating device sends the setpoint to the controller
            "O-3": _com_object("3/0/2", write=True, device="1.1.1"),
            "O-4": _com_object("3/0/2", write=False, read=False, device="1.1.2"),
        },
    }
    function = _function("Heating", "FT-9", "P-2", ("3/0/1", "TempRoom"), ("3/0/2", ""))
    assert _function_roles(project, function).addresses == {
        "TempRoom": "3/0/1",
        "TempRoomSetpoint": "3/0/2",
    }
    assert _build_platform_suggestion(project, function) is not None


def test_command_object_reporting_its_changes() -> None:
    """Test an actuator's command object with the transmit flag is a command."""
    project = {
        **TEST_PROJECT,
        "communication_objects": {
            # the switching object sends changes made on the actuator
            "O-1": _com_object("1/0/1", write=True, transmit=True, device="1.1.1"),
            "O-2": _com_object("1/0/2", write=False, device="1.1.1"),
            # a push button sending the switching command only
            "O-3": _com_object("1/0/1", write=False, read=False, device="1.1.2"),
        },
    }
    function = _function("Light", "FT-1", "P-2", ("1/0/1", ""), ("1/0/2", "InfoOnOff"))
    assert _function_roles(project, function).addresses == {
        "SwitchOnOff": "1/0/1",
        "InfoOnOff": "1/0/2",
    }
    # a setpoint object with all flags set, the controller measuring itself
    project = {
        **TEST_PROJECT,
        "communication_objects": {
            "O-1": _com_object("3/0/1", write=False, device="1.1.1"),
            "O-2": _com_object(
                "3/0/2", write=True, read=True, transmit=True, device="1.1.1"
            ),
        },
    }
    function = _function("Heating", "FT-9", "P-2", ("3/0/1", "TempRoom"), ("3/0/2", ""))
    assert _function_roles(project, function).addresses == {
        "TempRoom": "3/0/1",
        "TempRoomSetpoint": "3/0/2",
    }


@pytest.mark.parametrize(
    "role", [pytest.param("", id="empty"), pytest.param(_GUID, id="guid")]
)
def test_second_temperature_input_is_no_setpoint(role: str) -> None:
    """Test a controller's second temperature input doesn't compete with the setpoint."""
    logic = _com_object("3/0/6", write=True, read=True, transmit=True, device="1.1.9")
    project = {
        **TEST_PROJECT,
        "communication_objects": {
            # a sensor sends the room temperature to the controller
            "O-1": _com_object("3/0/1", write=False, device="1.1.5"),
            "O-2": _com_object("3/0/1", write=True, transmit=True, device="1.1.1"),
            # the controller receives the setpoint
            "O-3": _com_object("3/0/2", write=True, device="1.1.1"),
            # and a second temperature on an input object with the transmit flag,
            # written by a logic sending on another address
            "O-4": _com_object("3/0/6", write=True, transmit=True, device="1.1.1"),
            "O-5": {**logic, "group_address_links": ["9/0/1", "3/0/6"]},
        },
    }
    function = _function(
        "Heating", "FT-9", "P-2", ("3/0/1", role), ("3/0/2", role), ("3/0/6", role)
    )
    assert _function_roles(project, function).addresses == {
        "TempRoom": "3/0/1",
        "TempRoomSetpoint": "3/0/2",
    }
    assert _build_platform_suggestion(project, function) is not None


def test_deprecated_dimmable_light_on_a_push_button() -> None:
    """Test a brightness an actuator reports doesn't make its display an actuator."""
    project = {
        **TEST_PROJECT,
        "communication_objects": {
            # the push button switches, the actuator reports both states to its LEDs
            "O-1": _com_object("1/0/1", write=True, device="1.1.1"),
            "O-2": _com_object("1/0/1", write=False, read=False, device="1.1.2"),
            "O-3": _com_object("1/0/2", write=False, device="1.1.1"),
            "O-4": _com_object("1/0/2", write=True, device="1.1.2"),
            "O-5": _com_object("1/0/4", write=False, device="1.1.1"),
            "O-6": _com_object("1/0/4", write=True, device="1.1.2"),
        },
    }
    function = _function(
        "Light",
        "FT-2",
        "P-2",
        ("1/0/1", ""),
        ("1/0/2", "InfoOnOff"),
        ("1/0/4", "InfoDimmingValue"),
    )
    assert _function_roles(project, function).addresses["SwitchOnOff"] == "1/0/1"
    assert _build_platform_suggestion(project, function) is not None


def test_push_button_showing_a_wind_alarm() -> None:
    """Test a stored alarm a push button shows doesn't hide the cover's command."""
    project = {
        **TEST_PROJECT,
        "group_addresses": {
            **TEST_PROJECT["group_addresses"],
            "2/0/5": _group_address("2/0/5", {"main": 1, "sub": 5}),
        },
        "communication_objects": {
            # the push button moves the cover
            "O-1": _com_object("2/0/1", write=True, device="1.1.1"),
            "O-2": _com_object("2/0/1", write=False, read=False, device="1.1.2"),
            # a weather station sends the wind alarm the push button shows
            "O-3": _com_object("2/0/5", write=False, device="1.1.5"),
            "O-4": _com_object("2/0/5", write=True, device="1.1.2"),
        },
    }
    function = _function("Blind", "FT-7", "P-3", ("2/0/1", ""), ("2/0/5", "WindAlarm"))
    assert _function_roles(project, function).addresses == {"MoveUpDown": "2/0/1"}
