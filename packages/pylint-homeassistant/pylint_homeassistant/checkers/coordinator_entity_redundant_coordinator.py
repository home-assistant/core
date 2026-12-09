"""Checker for coordinator entities that store their coordinator twice.

``CoordinatorEntity.__init__`` already stores the coordinator it is given as
``self.coordinator``, so assigning it to another attribute in the subclass is
redundant.

The coordinator is followed from ``CoordinatorEntity.__init__`` back through
the ``__init__`` methods of intermediate base entities, so it is found whatever
the parameter is called and wherever it is passed, positionally or as
``coordinator=``. Only an assignment of that parameter itself, also with an
annotation (``self._coordinator: MyCoordinator = coordinator``), is flagged.
Assigning something derived from it (``coordinator.data``), or a second
coordinator that is not passed to ``CoordinatorEntity``, is not flagged.

``W7470`` (``home-assistant-coordinator-entity-redundant-coordinator``)
"""

import astroid
from astroid import nodes
from pylint.checkers import BaseChecker
from pylint.lint import PyLinter

from pylint_homeassistant.helpers.ast_utils import extended_ancestors
from pylint_homeassistant.helpers.module_info import is_integration_module

_COORDINATOR_ENTITY_QNAME = "homeassistant.helpers.update_coordinator.CoordinatorEntity"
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


def _mro(class_node: nodes.ClassDef, depth: int = 0) -> list[nodes.ClassDef]:
    """Return the MRO of *class_node*.

    astroid drops a subscript base such as ``CoordinatorEntity[MyCoordinator]``
    when it can't infer it, so then the bases are followed depth first instead.
    """
    try:
        mro: list[nodes.ClassDef] = class_node.mro()
    except astroid.exceptions.MroError, astroid.exceptions.InferenceError:
        pass
    else:
        if any(klass.qname() == _COORDINATOR_ENTITY_QNAME for klass in mro):
            return mro
    result = [class_node]
    if depth > _MAX_DEPTH:
        return result
    for base in class_node.bases:
        if isinstance(base, nodes.Subscript):
            base = base.value
        try:
            inferred = next(base.infer())
        except astroid.exceptions.InferenceError, StopIteration:
            continue
        if isinstance(inferred, nodes.ClassDef):
            result.extend(
                klass for klass in _mro(inferred, depth + 1) if klass not in result
            )
    return result


def _parent_init_call(
    class_node: nodes.ClassDef, init: nodes.FunctionDef
) -> tuple[nodes.Call, nodes.ClassDef, nodes.FunctionDef, int] | None:
    """Return the call to the parent ``__init__`` and the ``__init__`` it calls.

    The last item is the number of arguments the call leaves out at the start,
    ``self`` for ``super().__init__(...)``.
    """
    for call in init.nodes_of_class(nodes.Call, skip_klass=nodes.FunctionDef):
        match call.func:
            case nodes.Attribute(
                attrname="__init__", expr=nodes.Call(func=nodes.Name(name="super"))
            ):
                mro = _mro(class_node)
                if (target := _find_init(mro[1:])) is not None:
                    return call, *target, 1
                return None
            case nodes.Attribute(attrname="__init__", expr=nodes.Name() as base):
                # CoordinatorEntity.__init__(self, coordinator)
                try:
                    inferred = next(base.infer())
                except astroid.exceptions.InferenceError, StopIteration:
                    continue
                if not isinstance(inferred, nodes.ClassDef):
                    continue
                if (target := _find_init(_mro(inferred))) is not None:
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
    class_node: nodes.ClassDef, init: nodes.FunctionDef, depth: int = 0
) -> str | None:
    """Return the parameter of *init* that ends up in ``CoordinatorEntity``."""
    if depth > _MAX_DEPTH:
        return None
    if (parent := _parent_init_call(class_node, init)) is None:
        return None
    call, target_class, target, skipped = parent
    if target_class.qname() == _COORDINATOR_ENTITY_QNAME:
        param: str | None = "coordinator"
    else:
        param = _coordinator_param(target_class, target, depth + 1)
    if param is None:
        return None
    match _passed_argument(call, target, param, skipped):
        case nodes.Name(name=str(name)) if name in init.argnames():
            return name
    return None


class CoordinatorEntityRedundantCoordinatorChecker(BaseChecker):
    """Checker for coordinator entities that store their coordinator twice."""

    name = "home_assistant_coordinator_entity_redundant_coordinator"
    priority = -1
    msgs = {
        "W7470": (
            (
                "The coordinator is already stored as `self.coordinator` by "
                "`CoordinatorEntity.__init__`, use that instead"
            ),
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
            or (param := _coordinator_param(node, init)) is None
        ):
            return

        for assign in init.nodes_of_class(
            nodes.AssignAttr, skip_klass=nodes.FunctionDef
        ):
            match assign:
                case nodes.AssignAttr(
                    expr=nodes.Name(name="self"),
                    parent=nodes.Assign(value=nodes.Name(name=value))
                    | nodes.AnnAssign(value=nodes.Name(name=value)),
                ) if value == param:
                    self.add_message(
                        "home-assistant-coordinator-entity-redundant-coordinator",
                        node=assign.parent,
                    )


def register(linter: PyLinter) -> None:
    """Register the checker."""
    linter.register_checker(CoordinatorEntityRedundantCoordinatorChecker(linter))
