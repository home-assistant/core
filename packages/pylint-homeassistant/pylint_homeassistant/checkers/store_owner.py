"""Checker that a ``Store`` gets an owner.

The owner is written to the storage file. It tells which integration or config
entry the file belongs to.

``W7473`` (``home-assistant-store-missing-owner``)
"""

from collections.abc import Iterable

from astroid import nodes
from pylint.checkers import BaseChecker
from pylint.checkers.utils import safe_infer
from pylint.lint import PyLinter

from pylint_homeassistant.helpers.ast_utils import extended_ancestors

_STORE_QNAME = "homeassistant.helpers.storage.Store"


def _has_owner(node: nodes.Call) -> bool:
    """Return True if *node* passes an owner, or can pass one through ``**kwargs``."""
    for keyword in node.keywords:
        match keyword:
            case nodes.Keyword(arg="owner", value=nodes.Const(value=None)):
                return False
            case nodes.Keyword(arg="owner"):
                return True
    return any(keyword.arg is None for keyword in node.keywords)


def _uses_store_init(classes: Iterable[nodes.ClassDef]) -> bool:
    """Return True if the first ``__init__`` in *classes* is the one of ``Store``."""
    for class_node in classes:
        if class_node.qname() == _STORE_QNAME:
            return True
        if "__init__" in class_node.locals:
            return False
    return False


def _calls_store_init(node: nodes.Call) -> bool:
    """Return True if *node* calls ``Store.__init__``."""
    match node.func:
        case nodes.Attribute(
            attrname="__init__", expr=nodes.Call(func=nodes.Name(name="super"))
        ):
            scope = node.scope().parent
            return isinstance(scope, nodes.ClassDef) and _uses_store_init(
                extended_ancestors(scope)
            )
        case nodes.Subscript(value=func) | func:
            class_node = safe_infer(func)
            return isinstance(class_node, nodes.ClassDef) and _uses_store_init(
                (class_node, *extended_ancestors(class_node))
            )


class StoreOwnerChecker(BaseChecker):
    """Checker that a store gets an owner."""

    name = "home_assistant_store_owner"
    priority = -1
    msgs = {
        "W7473": (
            "Pass `owner` to `Store`",
            "home-assistant-store-missing-owner",
            (
                "Used when a `Store` is created without an `owner`. The owner is "
                "the config entry or the integration domain that the stored data "
                "belongs to."
            ),
        ),
    }
    options = ()

    _is_home_assistant = False

    def visit_module(self, node: nodes.Module) -> None:
        """Record if the module is part of Home Assistant."""
        self._is_home_assistant = node.name.startswith("homeassistant.")

    def visit_call(self, node: nodes.Call) -> None:
        """Flag a call that creates a ``Store`` without an owner."""
        if self._is_home_assistant and not _has_owner(node) and _calls_store_init(node):
            self.add_message("home-assistant-store-missing-owner", node=node)


def register(linter: PyLinter) -> None:
    """Register the checker."""
    linter.register_checker(StoreOwnerChecker(linter))
