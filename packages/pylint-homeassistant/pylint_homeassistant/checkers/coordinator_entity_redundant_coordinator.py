"""Checker for coordinator entities that store their coordinator twice.

``CoordinatorEntity.__init__`` already stores the coordinator it is given as
``self.coordinator``, so assigning it to another attribute in the subclass is
redundant.

The coordinator is followed back from ``BaseCoordinatorEntity.__init__``, which
stores it, through every ``__init__`` along the MRO of the entity, so it is
found whatever the parameter is called and wherever it is passed, positionally
or as ``coordinator=``. Only an assignment of that parameter itself, also with
an annotation (``self._coordinator: MyCoordinator = coordinator``), is flagged.
Assigning something derived from it (``coordinator.data``), a second
coordinator that doesn't reach ``BaseCoordinatorEntity``, or a parameter that
is assigned again in ``__init__`` is not flagged. Entities whose MRO can't be
worked out, and ``__init__`` methods with more than one parent ``__init__``
call or with ``super(...)`` arguments, are skipped, and so are entities where
an ``__init__`` along the chain sets ``self.coordinator`` to something else.
Assignments before the parent ``__init__`` call are not flagged, as the call
may read them.

``W7471`` (``home-assistant-coordinator-entity-redundant-coordinator``)
"""

import astroid
from astroid import nodes
from pylint.checkers import BaseChecker
from pylint.lint import PyLinter

from pylint_homeassistant.helpers.ast_utils import (
    UnresolvedMroError,
    c3_mro,
    extended_ancestors,
)
from pylint_homeassistant.helpers.module_info import is_integration_module

_COORDINATOR_ENTITY_QNAME = "homeassistant.helpers.update_coordinator.CoordinatorEntity"
_BASE_COORDINATOR_ENTITY_QNAME = (
    "homeassistant.helpers.update_coordinator.BaseCoordinatorEntity"
)
_MAX_DEPTH = 5


def _is_coordinator_entity(class_node: nodes.ClassDef) -> bool:
    """Return True if the class is a ``CoordinatorEntity``."""
    return any(
        ancestor.qname() == _COORDINATOR_ENTITY_QNAME
        for ancestor in extended_ancestors(class_node)
    )


def _find_init(
    classes: list[nodes.ClassDef],
) -> tuple[nodes.ClassDef, nodes.FunctionDef] | None:
    """Return the first class in *classes* that defines ``__init__``."""
    for klass in classes:
        if isinstance(
            init := klass.locals.get("__init__", [None])[0], nodes.FunctionDef
        ):
            return klass, init
    return None


def _parent_init_call(
    klass: nodes.ClassDef, init: nodes.FunctionDef, mro: list[nodes.ClassDef]
) -> tuple[nodes.Call, nodes.ClassDef, nodes.FunctionDef, int] | None:
    """Return the call to the parent ``__init__`` and the ``__init__`` it calls.

    *init* is defined on *klass* and *mro* is the MRO of the entity being
    checked, which ``super()`` follows. The last item is the number of
    arguments the call leaves out at the start, ``self`` for
    ``super().__init__(...)``. Only an ``__init__`` with a single parent call
    is followed, as separate calls may pass different coordinators.
    """
    calls = [
        call
        for call in init.nodes_of_class(nodes.Call, skip_klass=nodes.FunctionDef)
        if isinstance(call.func, nodes.Attribute)
        and call.func.attrname == "__init__"
        and (
            isinstance(call.func.expr, nodes.Name)
            or (
                isinstance(call.func.expr, nodes.Call)
                and isinstance(call.func.expr.func, nodes.Name)
                and call.func.expr.func.name == "super"
            )
        )
    ]
    if len(calls) != 1:
        return None
    call = calls[0]
    match call.func:
        case nodes.Attribute(
            expr=nodes.Call(func=nodes.Name(name="super"), args=[], keywords=[])
        ):
            position = next(
                (
                    index
                    for index, item in enumerate(mro)
                    if item.qname() == klass.qname()
                ),
                None,
            )
            if position is None:
                return None
            if (target := _find_init(mro[position + 1 :])) is not None:
                return call, *target, 1
        case nodes.Attribute(expr=nodes.Name() as base):
            # CoordinatorEntity.__init__(self, coordinator)
            try:
                inferred = next(base.infer())
            except astroid.exceptions.InferenceError, StopIteration:
                return None
            if not isinstance(inferred, nodes.ClassDef):
                return None
            try:
                base_mro = c3_mro(inferred)
            except UnresolvedMroError:
                return None
            if (target := _find_init(base_mro)) is not None:
                return call, *target, 0
    return None


def _passed_argument(
    call: nodes.Call, target: nodes.FunctionDef, param: str, skipped: int
) -> nodes.NodeNG | None:
    """Return the argument *call* passes for parameter *param* of *target*."""
    for keyword in call.keywords:
        if keyword.arg == param:
            return keyword.value
    positional = [arg.name for arg in (*target.args.posonlyargs, *target.args.args)]
    if param not in positional:
        return None
    index = positional.index(param) - skipped
    if index < 0 or index >= len(call.args):
        return None
    if any(isinstance(arg, nodes.Starred) for arg in call.args[: index + 1]):
        return None
    return call.args[index]


def _coordinator_param(
    klass: nodes.ClassDef,
    init: nodes.FunctionDef,
    mro: list[nodes.ClassDef],
    depth: int = 0,
) -> str | None:
    """Return the parameter of *init* that ends up in ``self.coordinator``.

    Returns None when *init*, or an ``__init__`` it calls, sets
    ``self.coordinator`` to something else.
    """
    if depth > _MAX_DEPTH:
        return None
    if (parent := _parent_init_call(klass, init, mro)) is None:
        return None
    call, target_class, target, skipped = parent
    if target_class.qname() == _BASE_COORDINATOR_ENTITY_QNAME:
        param: str | None = "coordinator"
    else:
        param = _coordinator_param(target_class, target, mro, depth + 1)
    if param is None:
        return None
    match _passed_argument(call, target, param, skipped):
        # A parameter that is assigned again may hold something else
        case nodes.Name(name=str(name)) if (
            name in init.argnames()
            and len(init.locals.get(name, [])) == 1
            and not any(
                _replaces_coordinator(assign, name)
                for assign in init.nodes_of_class(
                    nodes.AssignAttr, skip_klass=nodes.FunctionDef
                )
            )
        ):
            return name
    return None


def _replaces_coordinator(assign: nodes.AssignAttr, param: str) -> bool:
    """Return True if *assign* sets ``self.coordinator`` to another value."""
    match assign:
        case nodes.AssignAttr(attrname="coordinator", expr=nodes.Name(name="self")):
            match assign.parent:
                case (
                    nodes.Assign(value=nodes.Name(name=value))
                    | nodes.AnnAssign(value=nodes.Name(name=value))
                ) if value == param:
                    return False
                case nodes.AnnAssign(value=None):
                    return False
            return True
    return False


class CoordinatorEntityRedundantCoordinatorChecker(BaseChecker):
    """Checker for coordinator entities that store their coordinator twice."""

    name = "home_assistant_coordinator_entity_redundant_coordinator"
    priority = -1
    msgs = {
        "W7471": (
            "`self.coordinator` is already set by `CoordinatorEntity.__init__`, %s",
            "home-assistant-coordinator-entity-redundant-coordinator",
            (
                "Used when a CoordinatorEntity assigns the coordinator it "
                "passes to `CoordinatorEntity.__init__` to an attribute, while "
                "`CoordinatorEntity` already stores it as `self.coordinator`."
            ),
        ),
    }
    options = ()

    _in_integration = False

    def visit_module(self, node: nodes.Module) -> None:
        """Only check integration modules."""
        self._in_integration = is_integration_module(node.name)

    def visit_classdef(self, node: nodes.ClassDef) -> None:
        """Check the ``__init__`` of coordinator entities."""
        if not self._in_integration:
            return

        init = node.locals.get("__init__", [None])[0]
        if (
            not isinstance(init, nodes.FunctionDef)
            or init.parent is not node
            or not _is_coordinator_entity(node)
        ):
            return
        try:
            mro = c3_mro(node)
        except UnresolvedMroError:
            return
        if (param := _coordinator_param(node, init, mro)) is None or (
            parent := _parent_init_call(node, init, mro)
        ) is None:
            return
        parent_call_end = parent[0].tolineno
        for assign in init.nodes_of_class(
            nodes.AssignAttr, skip_klass=nodes.FunctionDef
        ):
            match assign:
                # Before the parent call, the assignment may still be needed
                case nodes.AssignAttr(
                    expr=nodes.Name(name="self"),
                    parent=nodes.Assign(value=nodes.Name(name=value))
                    | nodes.AnnAssign(value=nodes.Name(name=value)),
                ) if value == param and assign.fromlineno > parent_call_end:
                    self.add_message(
                        "home-assistant-coordinator-entity-redundant-coordinator",
                        node=assign.parent,
                        args=(
                            "remove this assignment"
                            if assign.attrname == "coordinator"
                            else f"use it instead of `self.{assign.attrname}`",
                        ),
                    )


def register(linter: PyLinter) -> None:
    """Register the checker."""
    linter.register_checker(CoordinatorEntityRedundantCoordinatorChecker(linter))
