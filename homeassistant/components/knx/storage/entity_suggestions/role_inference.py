"""Infer the roles of the group addresses of a building function.

A stored role of the function type is kept when the selector of its config key
accepts the DPT of the group address. A group address without a stored role, or
with a user-defined one (a GUID ETS gives addresses added to a function later),
gets a role only when its DPT fits a single free function point that no other
such address fits.

The communication objects linked to the group addresses tell the direction: a
command is received by an actuator of the function, a state sent by it. They
narrow the fitting points down to the command or the state points; when they
contradict each other, the address gets no role. Sensor values, push buttons
and their status LEDs, visualisations and gateways with generic objects are
told apart by the flags of their objects and by the device they belong to.
"""

from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
import re
from typing import TYPE_CHECKING, Final

from xknxproject.models import DPTType, Function, KNXProject

from .functional_blocks import _ga_dpt_valid_for_selector

if TYPE_CHECKING:
    from .functions import RoleTarget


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


def linked_objects(project: KNXProject) -> LinkedObjects:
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
            & (linked.receivers.get(address, set()) - actuators)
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
            | (
                linked.receivers.get(address, set())
                & linked.readable_senders.get(address, set())
            )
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
        ) or receivers_of_commands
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
    feedback_sources = set().union(
        *(
            state_devices[address]
            for address in evidence.state_points - evidence.measured
        )
    ) | ((receivers_of_commands | evidence.stored_state_senders) & actuators)
    state_devices = {
        address: set()
        if address in sensed
        else evidence.sent_states[address]
        | (linked.sent_only.get(address, set()) & feedback_sources)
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
            or linked.senders.get(address, set()) & (actuators - evidence.sources)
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
    # a command only an actuator's object also sending it tells yields to one the
    # actuator receives without sending (a controller's second temperature input
    # is no setpoint)
    if known.actuators:
        reporting = {
            address
            for address in fitting
            if known.directions[address] is _Direction.COMMAND
            and not view.linked.only_receivers.get(address, set()) & known.actuators
        }
        received = {
            role
            for address in fitting.keys() - reporting
            if known.directions[address] is _Direction.COMMAND
            for role in fitting[address]
            if view.is_command(role)
        }
        for address in reporting:
            fitting[address] = [
                role for role in fitting[address] if role not in received
            ]
    # a point that several addresses fit would be a guess as well, also when
    # another of them fits further points or is only sent by a sensor - but an
    # address of the point's subtype beats one of only its main number (a lock
    # object of 1.x), which still takes a point only if it fits that one alone
    untyped = {
        address
        for address in fitting
        if (dpt := view.dpt_of(address)) is not None and dpt["sub"] is None
    }
    exact = {
        role
        for address, points in fitting.items()
        if address not in untyped
        for role in points
    }
    fitted_by = Counter(
        role
        for address, points in fitting.items()
        for role in points
        if address not in untyped or role not in exact
    )
    return {
        role: address
        for address, points in fitting.items()
        if len(points) == 1
        and fitted_by[role := points[0]] == 1
        and not (address in untyped and role in exact)
        # an address only sent takes a measurement, the sensor's value, or a
        # state no command of the function fits (a valve position), and no
        # other state without a command beside it
        and (
            known.directions[address] is not _Direction.SENT
            or address in measurements
            or role in _MEASUREMENT_POINTS
            or not any(
                _fits_role(dpt, view.point_dpts[other], True)
                for other in view.point_dpts
                if view.is_command(other) and (dpt := view.dpt_of(address))
            )
        )
        and takes(address, role)
    }


def function_roles(
    project: KNXProject,
    function: Function,
    point_dpts: dict[str, tuple[int, int]],
    targets: dict[str, tuple[RoleTarget, ...]],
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
        linked = linked_objects(project)
    references = list(function["group_addresses"].values())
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
        if role in point_dpts and role not in roles.addresses and takes(address, role):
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
