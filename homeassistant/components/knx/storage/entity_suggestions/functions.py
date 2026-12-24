"""Entity suggestions from the building functions of project data.

A function of a room or other space (switchable light, dimmable light, sun
protection, heating, socket, ...) has a type from the KNX master data and links
group addresses in roles - the function points of its type. Most projects have
functions, while KNX Information Model semantics of channels are still rare.

Each role maps to a datapoint of the KNX Information Model, which resolves to
its config key through the DPA annotations of the platform schema (climate has
none yet and maps its roles to config keys itself).

- A stored role of the function type is used when the selector of its config key
  accepts the DPT of the group address.
- A group address without a stored role only gets one when its DPT fits exactly
  one free function point of the type, and no other such address fits that point.
  Otherwise, and without a DPT, it is left unmatched: a wrong guess writes to the
  wrong address, which is worse than no suggestion.
- A command role (written by the entity) only goes to a group address a linked
  communication object receives (communication and write flags), as far as the
  project knows its links.
- A command address is only also read back when a linked communication object
  answers reads of it (communication and read flags) as its first group address:
  an object sends its responses on that one.
"""

from collections import Counter, defaultdict
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from functools import cache
import re
from typing import TYPE_CHECKING, Any, Final, Required, TypedDict, override

from awesomeversion import AwesomeVersion
import probatio
from xknxproject.models import DPTType, Function, KNXProject

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant

from .. import dpa
from ..const import CONF_DPT, CONF_GA_PASSIVE
from ..entity_store_schema import KNX_SCHEMA_FOR_PLATFORM
from ..knx_selector import GASelector
from .areas import space_area_ids, space_names, space_own_names
from .base import SuggestionProvider
from .const import (
    PlatformSuggestion,
    ProviderResult,
    ProviderSuggestion,
    SuggestedGroupAddress,
)
from .functional_blocks import (
    ConfigPath,
    GaSlot,
    _collect_dpa_index,
    _dpt_select_value,
    _ga_dpt_valid_for_selector,
    _iter_ga_selectors,
)

if TYPE_CHECKING:
    from ...knx_module import KNXModule

# first xknxproject version parsing the functions of a project
MIN_FUNCTIONS_PARSER_VERSION = AwesomeVersion("3.3.0")

# Function type -> (role, DPT) of each function point in the master data order
FUNCTION_POINTS: Final[dict[str, tuple[tuple[str, tuple[int, int]], ...]]] = {
    # switchable light
    "FT-1": (("SwitchOnOff", (1, 1)), ("InfoOnOff", (1, 1))),
    # dimmable light (deprecated)
    "FT-2": (
        ("SwitchOnOff", (1, 1)),
        ("DimmingControl", (3, 7)),
        ("InfoDimmingValue", (5, 1)),
        ("InfoOnOff", (1, 1)),
    ),
    # sun protection (deprecated)
    "FT-3": (
        ("MoveUpDown", (1, 8)),
        ("StopStepUpDown", (1, 7)),
        ("WindAlarm", (1, 5)),
        ("RainAlarm", (1, 5)),
    ),
    # heating radiator, heating floor (deprecated)
    "FT-4": (
        ("TempRoom", (9, 1)),
        ("TempRoomSetpoint", (9, 1)),
        ("ValvePosition", (5, 1)),
        ("HVACMode", (20, 102)),
        ("WindowStatus", (1, 19)),
    ),
    "FT-5": (
        ("TempRoom", (9, 1)),
        ("TempRoomSetpoint", (9, 1)),
        ("ValvePosition", (5, 1)),
        ("HVACMode", (20, 102)),
        ("WindowStatus", (1, 19)),
    ),
    # dimmable light
    "FT-6": (
        ("SwitchOnOff", (1, 1)),
        ("DimmingControl", (3, 7)),
        ("DimmingValue", (5, 1)),
        ("InfoOnOff", (1, 1)),
        ("InfoDimmingValue", (5, 1)),
    ),
    # sun protection
    "FT-7": (
        ("MoveUpDown", (1, 8)),
        ("StopStepUpDown", (1, 7)),
        ("WindAlarm", (1, 5)),
        ("RainAlarm", (1, 5)),
        ("CurrentAbsolutePositionBlindsPercentage", (5, 1)),
        ("CurrentAbsolutePositionSlatPercentage", (5, 1)),
    ),
    # heating (switching variable)
    "FT-8": (
        ("TempRoom", (9, 1)),
        ("TempRoomSetpoint", (9, 1)),
        ("ValveSwitch", (1, 1)),
        ("HVACMode", (20, 102)),
        ("WindowStatus", (1, 19)),
    ),
    # heating (continuous variable)
    "FT-9": (
        ("TempRoom", (9, 1)),
        ("TempRoomSetpoint", (9, 1)),
        ("ValvePosition", (5, 1)),
        ("HVACMode", (20, 102)),
        ("WindowStatus", (1, 19)),
    ),
    # socket
    "FT-10": (("SwitchOnOff", (1, 1)), ("InfoOnOff", (1, 1))),
}

# role -> config path and slots of its group address, for a schema without DPAs
type RoleConfig = dict[str, tuple[ConfigPath, tuple[GaSlot, ...]]]


@dataclass(frozen=True)
class FunctionEntity:
    """The entity of a function type and the datapoint of each of its roles.

    Roles not listed are not used. All `required` roles have to be linked.
    """

    platform: Platform
    # role -> datapoint (DPA) annotated in the platform schema
    dpas: Mapping[str, str]
    required: tuple[str, ...]
    # roles of a platform schema without DPA annotations
    roles: RoleConfig = field(default_factory=dict)


@dataclass(frozen=True)
class RoleTarget:
    """A `write` or `state` key of the config a role's group address goes to."""

    path: ConfigPath
    slot: GaSlot
    selector: GASelector


_SWITCH_DPAS: Final = {
    "SwitchOnOff": dpa.FB417.SWITCH_ON_OFF,
    "InfoOnOff": dpa.FB417.INFO_ON_OFF,
}
_DIMMING_DPAS: Final = {
    "SwitchOnOff": dpa.FB418.SWITCH_ON_OFF,
    "InfoOnOff": dpa.FB418.INFO_ON_OFF,
}
_SUN_PROTECTION_DPAS: Final = {
    "MoveUpDown": dpa.FB800.MOVE_UP_DOWN,
    "StopStepUpDown": dpa.FB800.STOP_STEP_UP_DOWN,
}
_COVER_DPAS: Final = {
    **_SUN_PROTECTION_DPAS,
    "CurrentAbsolutePositionBlindsPercentage": (
        dpa.FB800.CURRENT_ABS_POS_BLINDS_PERCENT
    ),
    "CurrentAbsolutePositionSlatPercentage": dpa.FB800.CURRENT_ABS_POS_SLATS_PERCENT,
}
# the setpoint is an absolute temperature - written and read back on one address
_CLIMATE_ROLES: Final[RoleConfig] = {
    "TempRoom": (("ga_temperature_current",), ("state",)),
    "TempRoomSetpoint": (
        ("target_temperature", "ga_temperature_target"),
        ("write", "state"),
    ),
    "HVACMode": (("ga_operation_mode",), ("write", "state")),
    "ValvePosition": (("ga_valve",), ("state",)),
    # a switching valve tells whether the room is being heated
    "ValveSwitch": (("ga_active",), ("state",)),
}
_CLIMATE: Final = FunctionEntity(
    Platform.CLIMATE, {}, ("TempRoomSetpoint", "TempRoom"), _CLIMATE_ROLES
)

FUNCTION_ENTITIES: Final[dict[str, FunctionEntity]] = {
    "FT-1": FunctionEntity(Platform.LIGHT, _SWITCH_DPAS, ("SwitchOnOff",)),
    "FT-2": FunctionEntity(
        Platform.LIGHT,
        # "value" is the brightness command of this type (Characteristics
        # "central" in the master data); relative dimming is no brightness
        {**_DIMMING_DPAS, "InfoDimmingValue": dpa.FB418.ABS_SETVALUE_CONTROL},
        ("SwitchOnOff",),
    ),
    "FT-3": FunctionEntity(Platform.COVER, _SUN_PROTECTION_DPAS, ("MoveUpDown",)),
    "FT-4": _CLIMATE,
    "FT-5": _CLIMATE,
    "FT-6": FunctionEntity(
        Platform.LIGHT,
        {
            **_DIMMING_DPAS,
            "DimmingValue": dpa.FB418.ABS_SETVALUE_CONTROL,
            "InfoDimmingValue": dpa.FB418.ACTUAL_DIMMING_VALUE,
        },
        ("SwitchOnOff",),
    ),
    "FT-7": FunctionEntity(Platform.COVER, _COVER_DPAS, ("MoveUpDown",)),
    "FT-8": _CLIMATE,
    "FT-9": _CLIMATE,
    "FT-10": FunctionEntity(Platform.SWITCH, _SWITCH_DPAS, ("SwitchOnOff",)),
}


@cache
def _selectors(platform: Platform) -> dict[ConfigPath, GASelector]:
    """Map the config paths of a platform schema to their GASelector.

    A path in several options of a group select is the one of the first option.
    """
    found: dict[ConfigPath, GASelector] = {}
    for path, selector, _group_select in _iter_ga_selectors(
        KNX_SCHEMA_FOR_PLATFORM[platform], (), None
    ):
        found.setdefault(path, selector)
    return found


@cache
def _role_targets(function_type: str) -> dict[str, tuple[RoleTarget, ...]]:
    """Map the roles of a function type to the config keys of its entity.

    An entity shared by several function types only takes the roles of the type.
    """
    if (entity := FUNCTION_ENTITIES.get(function_type)) is None:
        return {}
    points = {role for role, _dpt in FUNCTION_POINTS[function_type]}
    targets: dict[str, tuple[RoleTarget, ...]] = {}
    dpa_index = _collect_dpa_index(entity.platform)
    for role, role_dpa in entity.dpas.items():
        if role in points:
            target = dpa_index[role_dpa]
            targets[role] = (RoleTarget(target.path, target.slot, target.selector),)
    selectors = _selectors(entity.platform)
    for role, (path, slots) in entity.roles.items():
        if role in points:
            targets[role] = tuple(
                RoleTarget(path, slot, selectors[path]) for slot in slots
            )
    return targets


class FunctionsState(StrEnum):
    """Availability of building functions in the project data."""

    NO_PROJECT = "no_project"
    OUTDATED_PARSER = "outdated_parser"
    NO_FUNCTIONS = "no_functions"
    OK = "ok"


class FunctionHints(TypedDict, total=False):
    """Hints of the functions provider."""

    state: Required[FunctionsState]
    parser_version: str
    function_types_found: list[str]


@dataclass(frozen=True)
class LinkedObjects:
    """What the communication objects linked to each group address do.

    Only objects with the communication flag take part on the bus. Group
    addresses without a linked object in the project are not included: whether
    anything receives or answers them is unknown.
    """

    # a linked object receives the group address (write flag)
    receives: dict[str, bool]
    # a linked object answers reads of the group address (read flag): only on its
    # first group address, as a response is sent on the object's sending address
    answers: dict[str, bool]
    # devices with an object receiving the group address without transmitting it
    # (write flag, no transmit flag): an actuator's input - or a push button's
    # status feedback
    only_receivers: dict[str, set[str]] = field(default_factory=dict)
    # devices with an object answering reads of the group address (its first), but
    # not receiving it (read, no write flag)
    state_senders: dict[str, set[str]] = field(default_factory=dict)
    # devices with an object receiving the group address (write flag)
    receivers: dict[str, set[str]] = field(default_factory=dict)
    # devices with an object sending the group address (its first): transmitting
    # it, or answering reads without receiving it
    senders: dict[str, set[str]] = field(default_factory=dict)
    # communication objects receiving the group address (write flag)
    receiving_objects: dict[str, set[str]] = field(default_factory=dict)
    # devices with an object answering reads of the group address (its first),
    # receiving it or not
    readable_senders: dict[str, set[str]] = field(default_factory=dict)
    # devices with a generic object on the group address (its first): sending,
    # receiving and answering reads - a gateway's
    generic_objects: dict[str, set[str]] = field(default_factory=dict)
    # devices with an object sending the group address (its first) without
    # receiving it (transmit or read, no write flag): a status, a sensor value or a
    # push button's command
    sent_only: dict[str, set[str]] = field(default_factory=dict)


def _linked_objects(project: KNXProject) -> LinkedObjects:
    """Collect what the communication objects linked to each group address do."""
    linked = LinkedObjects({}, {})
    for object_id, com_object in (project.get("communication_objects") or {}).items():
        flags = com_object["flags"]
        device = com_object["device_address"]
        for index, address in enumerate(com_object["group_address_links"]):
            linked.receives[address] = linked.receives.get(address, False) or (
                flags["communication"] and flags["write"]
            )
            linked.answers[address] = linked.answers.get(address, False) or (
                index == 0 and flags["communication"] and flags["read"]
            )
            if not flags["communication"]:
                continue
            # an object sends on its first group address only, by itself or
            # answering reads - a receiving object's replies are its own value
            transmits = index == 0 and flags["transmit"]
            responds = index == 0 and flags["read"]
            if transmits or (responds and not flags["write"]):
                linked.senders.setdefault(address, set()).add(device)
            if responds:
                linked.readable_senders.setdefault(address, set()).add(device)
                if transmits and flags["write"]:
                    linked.generic_objects.setdefault(address, set()).add(device)
            if flags["write"]:
                linked.receivers.setdefault(address, set()).add(device)
                linked.receiving_objects.setdefault(address, set()).add(object_id)
                if not transmits:
                    linked.only_receivers.setdefault(address, set()).add(device)
            elif transmits or responds:
                linked.sent_only.setdefault(address, set()).add(device)
                if responds:
                    linked.state_senders.setdefault(address, set()).add(device)
    return linked


def _fits(dpt: DPTType, point: tuple[int, int]) -> bool:
    """Whether a group address of `dpt` fits a function point of DPT `point`.

    One with only a main number fits the points of that number. A subtype has to
    be the point's: another one of the same main number can be encoded
    differently (5.010 is a count, 5.001 a percentage).
    """
    main, sub = point
    return dpt["main"] == main and dpt["sub"] in (None, sub)


@dataclass
class FunctionRoles:
    """The group address of each role of a function, and the inferred roles."""

    addresses: dict[str, str] = field(default_factory=dict)
    inferred: set[str] = field(default_factory=set)


# a role ETS gives a group address added to a function later: a random GUID,
# defined nowhere in the project
_USER_DEFINED_ROLE: Final = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.IGNORECASE
)


# function points of a measured value, which may reach the actuator from a sensor
_MEASUREMENT_POINTS: Final = {"TempRoom"}


class _Direction(StrEnum):
    """What the linked objects tell about a group address of a function."""

    COMMAND = "command"
    STATE = "state"
    # only sent, not by an actuator of the function: a sensor value - no role,
    # but a rival for the state points its DPT fits (nothing receives a command)
    SENT = "sent"
    # linked objects contradict each other: no role
    AMBIGUOUS = "ambiguous"
    # no linked object in the project
    UNKNOWN = "unknown"


def _state_devices(addresses: list[str], linked: LinkedObjects) -> dict[str, set[str]]:
    """The devices sending a state of each group address of a function.

    A state is sent by an object answering reads and not receiving it, on a
    device receiving another address of the function: an actuator. A device
    only sending it (a logic or a visualisation) tells nothing.
    """
    return {
        address: linked.state_senders.get(address, set())
        & set().union(
            *(
                linked.receivers.get(other, set())
                for other in addresses
                if other != address
            )
        )
        for address in addresses
    }


def _direction(
    address: str,
    state_devices: dict[str, set[str]],
    actuators: set[str],
    push_buttons: set[str],
    linked: LinkedObjects,
) -> _Direction:
    """Whether a group address of a function is a command or a state.

    A command is received by an object not sending it, on an actuator of the
    function if one is known - a push button receives the status the same way -
    and no other actuator sends it; without a known actuator, nothing may send
    it and no push button of the function receive it.
    """
    receivers = linked.only_receivers.get(address, set())
    state = bool(state_devices[address])
    if actuators:
        # an actuator's object also sending what it receives reports a change it
        # made itself (a switch object with the transmit flag): a command, unless
        # another device sends and receives it as well (a push button toggling
        # it) or an actuator's object sends it without receiving it (its state)
        command = bool(receivers & actuators) or bool(
            linked.receivers.get(address, set()) & actuators
            and not linked.senders.get(address, set())
            & linked.receivers.get(address, set()) - actuators
            and not linked.sent_only.get(address, set()) & actuators
            and not state
        )
    else:
        # a sender besides: the receiver may be a push button's status feedback
        command = bool(receivers - push_buttons) and not linked.senders.get(address)
    if command != state:
        return _Direction.COMMAND if command else _Direction.STATE
    if command:
        return _Direction.AMBIGUOUS
    if address in linked.sent_only:
        return _Direction.SENT
    if address in linked.receives:
        return _Direction.AMBIGUOUS
    return _Direction.UNKNOWN


def _generic_actuator(
    addresses: list[str],
    without_role: list[str],
    dpt_of: Callable[[str], DPTType | None],
    linked: LinkedObjects,
) -> tuple[set[str], dict[str, _Direction]]:
    """The actuators with generic objects, all flags set, and their directions.

    An actuator behind a gateway: it answers reads on a switching status (1.011)
    and has a generic object on a switching address (1.001, or main type 1
    without a subtype) - its command. A
    status tells nothing of addresses of another type or only received.
    """
    statuses = [address for address in addresses if _is_status(dpt_of(address))]
    commands = [
        address
        for address in addresses
        if statuses and (dpt := dpt_of(address)) is not None and _fits(dpt, (1, 1))
    ]
    sources = set().union(
        *(linked.readable_senders.get(address, set()) for address in statuses)
    ) & set().union(
        *(linked.generic_objects.get(address, set()) for address in commands)
    )
    directions: dict[str, _Direction] = {}
    for address in without_role:
        if address in statuses and linked.readable_senders.get(address, set()) & (
            sources
        ):
            directions[address] = _Direction.STATE
        elif address in commands and linked.generic_objects.get(address, set()) & (
            sources
        ):
            directions[address] = _Direction.COMMAND
    return sources, directions


def _command_receivers(linked: LinkedObjects, address: str) -> set[str]:
    """Devices receiving a command without sending it.

    A push button toggling it sends and receives it, on one object or two.
    """
    return linked.only_receivers.get(address, set()) - linked.senders.get(
        address, set()
    )


def _push_buttons(one_bit: list[str], linked: LinkedObjects) -> set[str]:
    """Devices sending one of the 1-bit addresses another device receives.

    They receive another one of them - push buttons with their status LED.
    """
    return {
        device
        for address in one_bit
        for device in linked.senders.get(address, set())
        if linked.receivers.get(address, set()) - {device}
        and any(
            device in linked.only_receivers.get(other, set())
            for other in one_bit
            if other != address
        )
    }


def _is_status(dpt: DPTType | None) -> bool:
    """Whether `dpt` is one only a state has: 1.011 (state)."""
    return dpt is not None and dpt["main"] == 1 and dpt["sub"] == 11


def _fits_role(dpt: DPTType, point: tuple[int, int], is_command: bool) -> bool:
    """Whether a group address of `dpt` fits a function point, by its role.

    Actuators often send a switching status as 1.011 (state).
    """
    return _fits(dpt, point) or (not is_command and point == (1, 1) and _is_status(dpt))


@dataclass(frozen=True)
class _FunctionView:
    """A function seen through its points and the links of its addresses."""

    project: KNXProject
    linked: LinkedObjects
    point_dpts: dict[str, tuple[int, int]]
    targets: dict[str, tuple[RoleTarget, ...]]
    # addresses with an own, a user-defined or no stored role
    addresses: list[str]
    # those without a stored role of the function type
    without_role: list[str]
    # addresses stored with a state role, also a further one with the same role,
    # or with a role of a point without a config key
    stored_states: set[str]

    def dpt_of(self, address: str) -> DPTType | None:
        """The DPT of a group address."""
        group_address = self.project["group_addresses"].get(address)
        return group_address["dpt"] if group_address is not None else None

    def is_command(self, role: str) -> bool:
        """Whether Home Assistant writes the role's group address."""
        return any(target.slot == "write" for target in self.targets.get(role, ()))

    def fitting(self, roles: Callable[[str], bool], *, command: bool) -> list[str]:
        """The addresses whose DPT fits a point of the roles, in that direction."""
        return [
            address
            for address in self.addresses
            if (dpt := self.dpt_of(address)) is not None
            and any(
                _fits_role(dpt, point, is_command=command)
                for role, point in self.point_dpts.items()
                if roles(role)
            )
        ]


@dataclass(frozen=True)
class _Evidence:
    """The evidence the links give of a function before any role is inferred."""

    sent_states: dict[str, set[str]]
    # addresses fitting a measurement point (a temperature)
    measured: set[str]
    # addresses fitting a mapped state point, not stored as a command
    state_points: set[str]
    # addresses that can be a command: unsent, they tell their receiver
    command_points: list[str]
    # those fitting a command point with a config key
    mapped_commands: set[str]
    # addresses whose subtype fits a single point of the function, a command
    single_commands: list[str]
    push_buttons: set[str]
    # actuators with generic objects and the directions they tell
    sources: set[str]
    gateway_directions: dict[str, _Direction]
    # whether such an actuator serves a command mapped for the function
    gateway_commands: bool
    stored_command_receivers: set[str]
    stored_state_senders: set[str]
    # devices receiving a stored measurement from another one: the controller
    stored_measurement_receivers: set[str]


def _evidence(view: _FunctionView, roles: FunctionRoles) -> _Evidence:
    """Collect the evidence the links and the stored roles give of a function."""
    linked, point_dpts, targets = view.linked, view.point_dpts, view.targets
    measurement_dpts = [
        point_dpts[role] for role in _MEASUREMENT_POINTS & point_dpts.keys()
    ]
    stored_commands = [
        address for role, address in roles.addresses.items() if view.is_command(role)
    ]
    # only an address fitting a state point of the function tells an actuator by
    # the state it sends (a push button may answer reads of a dimming command)
    state_points = set(
        view.fitting(
            lambda role: role in targets and not view.is_command(role), command=False
        )
    ).difference(stored_commands)
    # devices sending a 1-bit address of the function another device receives
    # and receiving another 1-bit one, both fitting mapped points: push buttons
    # with their status LED
    one_bit = [
        address
        for address in view.addresses
        if (dpt := view.dpt_of(address)) is not None
        and dpt["main"] == 1
        and any(
            _fits_role(dpt, point_dpts[role], view.is_command(role))
            for role in targets
            if role in point_dpts
        )
    ]
    # an address fitting or stored as a state only (a 1.011 status) tells no
    # actuator by being unsent
    command_points = [
        address
        for address in view.fitting(
            lambda role: role not in targets or view.is_command(role), command=True
        )
        if not _is_status(view.dpt_of(address)) and address not in view.stored_states
    ]
    # addresses whose subtype fits a single point of the function, a command (a
    # cover's 1.008): a command when received, unless an actuator reports on it
    single_commands = [
        address
        for address in view.addresses
        if (dpt := view.dpt_of(address)) is not None
        and dpt["sub"] is not None
        and len(
            fits := [role for role, point in point_dpts.items() if _fits(dpt, point)]
        )
        == 1
        and view.is_command(fits[0])
    ]
    sources, gateway_directions = _generic_actuator(
        view.addresses, view.without_role, view.dpt_of, linked
    )
    # a gateway tells the actuators only by a command mapped for the function (no
    # valve it switches)
    gateway_commands = any(
        linked.generic_objects.get(address, set()) & sources
        and not _is_status(view.dpt_of(address))
        for address in view.fitting(view.is_command, command=True)
    )
    # a command stored in ETS: every device receiving it and not sending it, also
    # one answering reads of it (a setpoint object with all flags set) - not a push
    # button toggling it, on one object or two
    stored_command_receivers = set().union(
        *(
            _command_receivers(linked, address)
            | linked.receivers.get(address, set())
            & linked.readable_senders.get(address, set())
            for address in stored_commands
            # an object answering reads sends it as its state: its receivers show
            # it (the brightness of a deprecated dimmable light on a push button)
            if not linked.state_senders.get(address)
        )
    )
    # a state stored in ETS: the devices sending it
    stored_state_senders = set().union(
        *(
            linked.senders.get(address, set())
            for role, address in roles.addresses.items()
            if role in targets
            and not view.is_command(role)
            and role not in _MEASUREMENT_POINTS
        )
    )
    return _Evidence(
        sent_states=_state_devices(view.addresses, linked),
        measured={
            address
            for address in view.addresses
            if (dpt := view.dpt_of(address)) is not None
            and any(_fits(dpt, point) for point in measurement_dpts)
        },
        state_points=state_points,
        command_points=command_points,
        mapped_commands=set(command_points).intersection(
            view.fitting(view.is_command, command=True)
        ),
        single_commands=single_commands,
        push_buttons=_push_buttons(one_bit, linked),
        sources=sources,
        gateway_directions=gateway_directions,
        gateway_commands=gateway_commands,
        stored_command_receivers=stored_command_receivers,
        stored_state_senders=stored_state_senders,
        stored_measurement_receivers=set().union(
            *(
                _command_receivers(linked, address)
                for role, address in roles.addresses.items()
                if role in _MEASUREMENT_POINTS
            )
        ),
    )


@dataclass
class _Pass:
    """The actuators and directions a pass of the inference found."""

    actuators: set[str]
    state_devices: dict[str, set[str]]
    directions: dict[str, _Direction]


def _known_actuators(
    evidence: _Evidence,
    state_devices: dict[str, set[str]],
    receivers_of_commands: set[str],
    view: _FunctionView,
) -> set[str]:
    """Identify the actuators of a function from its evidence."""
    linked = view.linked
    # devices sending a state of the function, else devices receiving a stored
    # command - unless an actuator with generic objects tells the directions of
    # its status and command (a visualisation receives the command as well)
    actuators = set().union(
        *(state_devices[address] for address in evidence.state_points)
    )
    if actuators or not evidence.gateway_commands:
        # else devices receiving a command inferred before
        actuators = (
            actuators
            | evidence.stored_command_receivers
            | evidence.stored_state_senders
            | evidence.stored_measurement_receivers
            or receivers_of_commands
        )
    if actuators:
        return actuators
    # else devices receiving a command address nothing sends: no status feedback -
    # but not a device answering reads on a status: a gateway's other addresses
    # tell nothing of what it only receives
    return (
        {
            device
            for address in evidence.command_points
            if not linked.senders.get(address)
            for device in linked.only_receivers.get(address, set())
        }
        - evidence.push_buttons
        - set().union(
            *(
                linked.readable_senders.get(address, set())
                for address in view.addresses
                if _is_status(view.dpt_of(address))
            )
        )
    )


def _evaluate_pass(
    view: _FunctionView, evidence: _Evidence, roles: FunctionRoles
) -> _Pass:
    """Re-evaluate the actuators and the directions of the group addresses.

    A command found in the previous pass can change sensors, actuators and
    directions.
    """
    linked = view.linked
    receivers_of_commands = evidence.stored_command_receivers.union(
        *(
            _command_receivers(linked, address)
            for role, address in roles.addresses.items()
            if view.is_command(role)
        )
    )
    # a measurement a device receiving a known command receives is its input:
    # sent by a sensor, though it answers reads and shows a state (a room
    # operating device showing the setpoint)
    sensed = {
        address
        for address in evidence.measured
        if linked.receivers.get(address, set()) & receivers_of_commands
    }
    state_devices = {
        address: set() if address in sensed else devices
        for address, devices in evidence.sent_states.items()
    }
    actuators = _known_actuators(evidence, state_devices, receivers_of_commands, view)
    # the feedback of an actuator known by another state, a known command or a
    # stored state is a state, answering reads or not - not of a device known by a
    # measurement only (a room operating device sends a setpoint)
    feedback_sources = (
        set().union(
            *(
                state_devices[address]
                for address in evidence.state_points - evidence.measured
            )
        )
        | (receivers_of_commands | evidence.stored_state_senders) & actuators
    )
    state_devices = {
        address: set()
        if address in sensed
        else evidence.sent_states[address]
        | linked.sent_only.get(address, set()) & feedback_sources
        for address in view.addresses
    }
    # another device sending a gateway's command without receiving it, a state or
    # a push button's command, or a known actuator sending it at all, leaves it
    # open; a readable status stays one
    generic = {
        address: direction
        if direction is _Direction.STATE
        or not (
            state_devices.get(address)
            or linked.sent_only.get(address, set())
            - linked.receivers.get(address, set())
            - evidence.sources
            or linked.senders.get(address, set()) & actuators - evidence.sources
        )
        else _Direction.AMBIGUOUS
        for address, direction in evidence.gateway_directions.items()
    }
    directions = {
        address: generic.get(address)
        or _direction(address, state_devices, actuators, evidence.push_buttons, linked)
        for address in view.without_role
    }
    directions |= {
        address: _Direction.COMMAND
        for address in evidence.single_commands
        if address in directions
        and generic.get(address) is not _Direction.AMBIGUOUS
        # received by a known actuator, if there is one
        and (receivers := linked.only_receivers.get(address, set()))
        and (not actuators or receivers & actuators)
        and not state_devices[address]
        # a sender receiving a command of the function, not its own, reports on
        # it (a controller its operating mode, not a panel showing a state)
        and not any(
            sender in linked.receivers.get(other, set())
            and sender not in linked.senders.get(other, set())
            for sender in linked.senders.get(address, set())
            for other in evidence.command_points
            # a value of a point without a config key (a wind alarm) a push
            # button shows tells nothing
            if other != address and other in evidence.mapped_commands
        )
    }
    return _Pass(actuators, state_devices, directions)


def _measurement_inputs(
    view: _FunctionView, roles: FunctionRoles, known: _Pass
) -> set[str]:
    """Values another device sends to an actuator receiving them.

    A measurement from a sensor is a state for Home Assistant, though the
    actuator receives it - unless the object receiving it also receives a known
    command: then it is another source of that command (a central setpoint).
    """
    linked, actuators = view.linked, known.actuators
    measurement_dpts = [
        view.point_dpts[role] for role in _MEASUREMENT_POINTS & view.point_dpts.keys()
    ]
    commands = [
        address for role, address in roles.addresses.items() if view.is_command(role)
    ]
    command_objects = set().union(
        *(linked.receiving_objects.get(address, set()) for address in commands)
    )
    return {
        address
        for address in view.without_role
        if known.directions[address] in (_Direction.COMMAND, _Direction.SENT)
        and linked.receivers.get(address, set()) & actuators
        # a sensor: sending it without receiving it (a visualisation does both)
        and linked.sent_only.get(address, set())
        - actuators
        - linked.receivers.get(address, set())
        and not linked.receiving_objects.get(address, set()) & command_objects
        and (dpt := view.dpt_of(address)) is not None
        and any(_fits(dpt, point) for point in measurement_dpts)
    }


def _unique_points(
    view: _FunctionView,
    roles: FunctionRoles,
    known: _Pass,
    rejected: set[tuple[str, str]],
    takes: Callable[[str, str], bool],
) -> dict[str, str]:
    """The free points a single address fits in its direction, and it only them."""
    free = [role for role in view.point_dpts if role not in roles.addresses]
    # with the measurement taken, another value sent to the actuator is a command
    # from another source (a room operating device sending the setpoint)
    measurements = (
        _measurement_inputs(view, roles, known)
        if _MEASUREMENT_POINTS.intersection(free)
        else set()
    )
    fitting: dict[str, list[str]] = {}
    for address in view.without_role:
        if address in fitting or address in roles.addresses.values():
            continue
        direction = known.directions[address]
        if direction is _Direction.AMBIGUOUS or (dpt := view.dpt_of(address)) is None:
            continue
        fitting[address] = [
            role
            for role in free
            if (role, address) not in rejected
            and _fits_role(dpt, view.point_dpts[role], view.is_command(role))
            and (
                # a measurement from a sensor, no command
                role in _MEASUREMENT_POINTS
                if address in measurements
                # a point without a target (an alarm) competes in any direction
                else role not in view.targets
                or direction is _Direction.UNKNOWN
                or view.is_command(role) == (direction is _Direction.COMMAND)
            )
        ]
    # a measurement the actuator receives beats a state it sends itself (the
    # current setpoint of a controller is no room temperature)
    for role in _MEASUREMENT_POINTS.intersection(free):
        if any(role in fitting.get(address, ()) for address in measurements):
            for address, points in fitting.items():
                if role in points and address not in measurements:
                    points.remove(role)
    # a point that several addresses fit would be a guess as well, also when
    # another of them fits further points or is only sent by a sensor
    fitted_by = Counter(role for points in fitting.values() for role in points)
    return {
        role: address
        for address, points in fitting.items()
        if len(points) == 1
        and fitted_by[role := points[0]] == 1
        # an address only sent takes a measurement, the sensor's value, and no
        # other state without a command beside it
        and (
            known.directions[address] is not _Direction.SENT
            or address in measurements
            or role in _MEASUREMENT_POINTS
        )
        and takes(address, role)
    }


def _function_roles(
    project: KNXProject,
    function: Function,
    linked: LinkedObjects | None = None,
) -> FunctionRoles:
    """Map the roles of a function to the address of their group address.

    A stored role is kept when the selector of its config key accepts the group
    address; a further group address stored with the same role is left
    unmatched, so a second status address never becomes a command. A group
    address without a stored role - or with a user-defined one, which ETS gives
    addresses added to a function later - gets one only when its DPT fits a
    single free function point that no other such address fits. The linked
    objects narrow this down to the command or the state points; when they
    contradict each other, the address gets no role. One stored with a role the
    function type doesn't have is left unmatched: it was given another purpose.
    """
    if linked is None:
        linked = _linked_objects(project)
    function_type = function["function_type"]
    point_dpts = dict(FUNCTION_POINTS.get(function_type, ()))
    references = list(function["group_addresses"].values())
    targets = _role_targets(function_type)
    view = _FunctionView(
        project,
        linked,
        point_dpts,
        targets,
        # an address stored with a role of another function type tells nothing
        [
            ref["address"]
            for ref in references
            if not ref["role"]
            or ref["role"] in point_dpts
            or _USER_DEFINED_ROLE.fullmatch(ref["role"])
        ],
        [
            ref["address"]
            for ref in references
            if not ref["role"] or _USER_DEFINED_ROLE.fullmatch(ref["role"])
        ],
        {
            ref["address"]
            for ref in references
            if (
                ref["role"] in targets
                and not any(target.slot == "write" for target in targets[ref["role"]])
            )
            # a point Home Assistant doesn't use (a wind alarm) is no command either
            or (ref["role"] in point_dpts and ref["role"] not in targets)
        },
    )
    roles = FunctionRoles()

    def takes(address: str, role: str) -> bool:
        if role not in view.targets:
            return False
        dpt = view.dpt_of(address)
        # a stored role on an address without DPT is the user's statement
        if dpt is not None and not all(
            _ga_dpt_valid_for_selector(dpt, target.selector)
            for target in view.targets[role]
        ):
            return False
        # known receivers that all don't write: a command would reach no one
        return not view.is_command(role) or linked.receives.get(address, True)

    for ref in references:
        role, address = ref["role"], ref["address"]
        if (
            role in point_dpts
            and role not in roles.addresses
            and not _USER_DEFINED_ROLE.fullmatch(role)
            and takes(address, role)
        ):
            roles.addresses[role] = address

    evidence = _evidence(view, roles)
    rejected: set[tuple[str, str]] = set()
    # a point taken by one address can leave a single one for another; each pass
    # assigns a free point or rejects an assignment for good, so it ends
    while True:
        known = _evaluate_pass(view, evidence, roles)
        # a command inferred before the actuators were known can turn out a state
        if stale := {
            role
            for role in roles.inferred
            if view.is_command(role)
            and known.directions[roles.addresses[role]]
            not in (_Direction.COMMAND, _Direction.UNKNOWN)
        }:
            rejected.update((role, roles.addresses.pop(role)) for role in stale)
            roles.inferred -= stale
            continue
        if not (found := _unique_points(view, roles, known, rejected, takes)):
            return roles
        # a command found first: it can make a measurement another source of it
        if any(view.is_command(role) for role in found):
            found = {
                role: address
                for role, address in found.items()
                if view.is_command(role)
            }
        roles.addresses.update(found)
        roles.inferred.update(found)


def _set_ga(
    config: dict[str, Any],
    target: RoleTarget,
    address: str,
    dpt: DPTType | None,
) -> None:
    """Set a group address in a nested `knx` config."""
    for key in target.path:
        config = config.setdefault(key, {})
    config.setdefault(CONF_GA_PASSIVE, [])
    config[target.slot] = address
    if (dpt_value := _dpt_select_value(dpt, target.selector)) is not None:
        config.setdefault(CONF_DPT, dpt_value)


def _build_platform_suggestion(
    project: KNXProject,
    function: Function,
    linked: LinkedObjects | None = None,
) -> tuple[Platform, PlatformSuggestion, dict[str, str]] | None:
    """Build the `knx` config of the entity a function becomes.

    Also returns whether each role used was stored or inferred.
    """
    if (entity := FUNCTION_ENTITIES.get(function["function_type"])) is None:
        return None
    if linked is None:
        linked = _linked_objects(project)
    roles = _function_roles(project, function, linked)
    if any(role not in roles.addresses for role in entity.required):
        return None
    targets = _role_targets(function["function_type"])
    # the role writing each config path; its feedback alone is no usable address
    writers = {
        target.path: role
        for role, role_targets in targets.items()
        for target in role_targets
        if target.slot == "write"
    }
    knx_config: dict[str, Any] = {}
    used: set[str] = set()
    used_roles: dict[str, str] = {}
    for role, role_targets in targets.items():
        if (address := roles.addresses.get(role)) is None:
            continue
        group_address = project["group_addresses"].get(address)
        dpt = group_address["dpt"] if group_address is not None else None
        for target in role_targets:
            if (writer := writers.get(target.path, role)) != role and (
                writer not in roles.addresses
            ):
                # eg. the brightness of a dimmable light without an absolute
                # brightness value: left unmatched, the light switches
                continue
            if (
                target.slot == "state"
                and writers.get(target.path) == role
                and not linked.answers.get(address, True)
            ):
                # reading the command address back: nothing would answer
                continue
            _set_ga(knx_config, target, address, dpt)
            used.add(address)
            used_roles[role] = "inferred" if role in roles.inferred else "stored"
    # the schema decides what a complete configuration needs
    try:
        KNX_SCHEMA_FOR_PLATFORM[entity.platform](knx_config)
    except probatio.Invalid:
        return None
    return (
        entity.platform,
        PlatformSuggestion(
            knx=knx_config,
            matched_group_addresses=[
                SuggestedGroupAddress(
                    address=address,
                    name=project["group_addresses"][address]["name"]
                    if address in project["group_addresses"]
                    else "",
                )
                for address in sorted(used)
            ],
            unmatched=sorted(
                {
                    ref["address"]
                    for ref in function["group_addresses"].values()
                    if ref["address"] not in used
                }
            ),
        ),
        used_roles,
    )


def _disambiguate_names(
    suggestions: list[ProviderSuggestion],
    area_ids: dict[str, str],
    own_names: dict[str, str],
) -> None:
    """Prefix names used multiple times with their space name.

    Names of functions with a suggested area are only compared within that
    area - the area tells the others apart, and the entity id gets the area
    name anyway. Of these, only functions of a space within the room, eg. a
    segment, get a prefix - the room's name is the area name already - and it
    is the space's own name, unless other spaces of that name in the area use
    the name too. Names of functions without an area are compared with all
    names.
    """
    areas = [area_ids.get(suggestion["space_id"] or "") for suggestion in suggestions]
    name_counts = Counter(suggestion["suggested_name"] for suggestion in suggestions)
    area_counts = Counter(
        (area, suggestion["suggested_name"])
        for area, suggestion in zip(areas, suggestions, strict=True)
    )
    # spaces of an area named alike, eg. "East / Window" and "West / Window"
    spaces_by_own_name: dict[tuple[str, str, str], set[str]] = defaultdict(set)
    for area, suggestion in zip(areas, suggestions, strict=True):
        if area is not None and (space_id := suggestion["space_id"]):
            key = (area, suggestion["suggested_name"], own_names.get(space_id, ""))
            spaces_by_own_name[key].add(space_id)
    for area, suggestion in zip(areas, suggestions, strict=True):
        name = suggestion["suggested_name"]
        prefix = suggestion["group_name"]
        if area is None:
            repeated = name_counts[name] > 1
        else:
            repeated = area_counts[area, name] > 1 and suggestion["space_id"] != area
            own_name = own_names.get(suggestion["space_id"] or "", "")
            if len(spaces_by_own_name[area, name, own_name]) == 1:
                prefix = own_name
        if repeated and prefix:
            suggestion["suggested_name"] = f"{prefix} {name}"


def _build_suggestions(project: KNXProject) -> list[ProviderSuggestion]:
    """Build suggestions for all functions of a type with an entity."""
    locations = project.get("locations") or {}
    group_names = space_names(locations)
    linked = _linked_objects(project)
    suggestions: list[ProviderSuggestion] = []
    for function_id, function in (project.get("functions") or {}).items():
        if (built := _build_platform_suggestion(project, function, linked)) is None:
            continue
        platform, platform_suggestion, used_roles = built
        suggestions.append(
            ProviderSuggestion(
                id=function_id,
                suggested_name=function["name"],
                group_id=function["space_id"],
                group_name=group_names.get(function["space_id"], ""),
                space_id=function["space_id"],
                secondary_info=function["usage_text"],
                platform_options=[platform.value],
                suggestions={platform.value: platform_suggestion},
                metadata={
                    "function_type": function["function_type"],
                    # role -> "stored" in the project or "inferred" from the DPT
                    "roles": used_roles,
                },
            )
        )
    _disambiguate_names(
        suggestions, space_area_ids(locations), space_own_names(locations)
    )
    return suggestions


class FunctionSuggestionProvider(SuggestionProvider):
    """Suggest entities from the building functions of imported project data."""

    provider_id = "fn"

    @override
    async def async_get_suggestions(
        self, hass: HomeAssistant, knx: KNXModule
    ) -> ProviderResult:
        """Generate entity suggestions from project data."""
        project = await knx.project.get_knxproject()
        if project is None:
            return ProviderResult(
                suggestions=[],
                hints=FunctionHints(state=FunctionsState.NO_PROJECT),
            )
        parser_version = project["info"]["xknxproject_version"]
        if AwesomeVersion(parser_version) < MIN_FUNCTIONS_PARSER_VERSION:
            return ProviderResult(
                suggestions=[],
                hints=FunctionHints(
                    state=FunctionsState.OUTDATED_PARSER,
                    parser_version=parser_version,
                ),
            )
        functions = project.get("functions") or {}
        if not functions:
            return ProviderResult(
                suggestions=[],
                hints=FunctionHints(state=FunctionsState.NO_FUNCTIONS),
            )
        return ProviderResult(
            suggestions=_build_suggestions(project),
            hints=FunctionHints(
                state=FunctionsState.OK,
                function_types_found=sorted(
                    {function["function_type"] for function in functions.values()}
                ),
            ),
        )
