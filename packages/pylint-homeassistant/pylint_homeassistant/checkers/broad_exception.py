"""Checker for catching every exception in integrations.

An integration should catch the specific exceptions its library raises, so a
bug in the integration or the library is not hidden or reported as a
connection error. Catching every exception is only accepted in:

- config, options, subentry and repair flows (any ``FlowHandler``), which
  show an ``unknown`` error instead of a stack trace, and
- background tasks, where an uncaught exception ends the task and is only
  logged by the event loop.

A function counts as a background task when a module of the same integration
passes it, or the coroutine it returns, to one of ``async_create_task``,
``async_create_background_task``, ``create_task``, ``ensure_future``
(on ``hass``, a config entry, the event loop, a task group or ``asyncio``) or
``threading.Thread(target=...)``. A ``try`` inside a ``while True:`` loop also
counts, as that is a listen or reconnect loop. Functions are matched by name.

Only integrations of type ``device``, ``hub`` and ``service`` are checked,
unless their quality scale is ``internal``. ``system``, ``entity``, ``helper``
and internal integrations are part of the framework and catch every exception
to protect Home Assistant from user and platform code.

Ruff's ``BLE001`` does not flag a broad ``except`` that re-raises (``raise X
from err``) or logs with ``exc_info``, the case this checker covers. A handler
that re-raises the same exception with a bare ``raise`` is allowed.

``W7470`` (``home-assistant-broad-exception-caught``)
"""

from functools import cache
from pathlib import Path

import astroid
from astroid import nodes
from pylint.checkers import BaseChecker
from pylint.lint import PyLinter

from pylint_homeassistant.const import IntegrationType
from pylint_homeassistant.helpers.integration import get_integration_dir, read_manifest
from pylint_homeassistant.helpers.module_info import parse_module

_BROAD_EXCEPTIONS = frozenset({"BaseException", "Exception"})
_CHECKED_INTEGRATION_TYPES = frozenset(
    {IntegrationType.DEVICE, IntegrationType.HUB, IntegrationType.SERVICE}
)
_FLOW_HANDLER = "homeassistant.data_entry_flow.FlowHandler"
_TASK_FACTORIES = frozenset(
    {
        "async_create_background_task",
        "async_create_task",
        "create_task",
        "ensure_future",
    }
)


def _broad_exception_name(handler: nodes.ExceptHandler) -> str | None:
    """Return the broad exception a handler catches, if any."""
    if handler.type is None:
        return "bare except"
    types = (
        handler.type.elts if isinstance(handler.type, nodes.Tuple) else [handler.type]
    )
    for exc_type in types:
        if isinstance(exc_type, nodes.Name) and exc_type.name in _BROAD_EXCEPTIONS:
            return str(exc_type.name)
    return None


def _callable_name(node: nodes.NodeNG) -> str | None:
    """Return the function name of ``func``, ``self.func`` or ``func()``."""
    if isinstance(node, nodes.Call):
        node = node.func
    match node:
        case nodes.Name(name=name) | nodes.Attribute(attrname=name):
            return str(name)
    return None


def _task_targets(module: nodes.Module) -> set[str]:
    """Return the names of the functions *module* runs as a task or thread."""
    targets: set[str] = set()
    for call in module.nodes_of_class(nodes.Call):
        match call.func:
            case nodes.Name(name=name) | nodes.Attribute(attrname=name):
                pass
            case _:
                continue
        if name in _TASK_FACTORIES:
            args = [*call.args, *(kw.value for kw in call.keywords or ())]
            targets.update(
                target
                for arg in args
                if isinstance(arg, nodes.Call)
                and (target := _callable_name(arg)) is not None
            )
        elif name == "Thread":
            targets.update(
                target
                for kw in call.keywords or ()
                if kw.arg == "target"
                and (target := _callable_name(kw.value)) is not None
            )
    return targets


@cache
def _integration_task_targets(integration_dir: Path) -> frozenset[str]:
    """Return the task targets of every module of an integration."""
    targets: set[str] = set()
    for path in integration_dir.rglob("*.py"):
        try:
            module = astroid.MANAGER.ast_from_file(str(path))
        except astroid.AstroidBuildingError:
            continue
        targets |= _task_targets(module)
    return frozenset(targets)


def _in_flow(node: nodes.NodeNG) -> bool:
    """Return True if *node* is inside a data entry flow."""
    scope: nodes.NodeNG | None = node
    while scope is not None:
        if isinstance(scope, nodes.ClassDef) and any(
            ancestor.qname() == _FLOW_HANDLER for ancestor in scope.ancestors()
        ):
            return True
        scope = scope.parent
    return False


def _in_while_true(node: nodes.Try) -> bool:
    """Return True if *node* is inside a ``while True:`` loop of its function."""
    frame = node.frame()
    parent = node.parent
    while parent is not None and parent is not frame:
        if (
            isinstance(parent, nodes.While)
            and isinstance(parent.test, nodes.Const)
            and parent.test.value
        ):
            return True
        parent = parent.parent
    return False


def _is_checked_integration_type(module: nodes.Module) -> bool:
    """Return True if the integration wraps a device or service library."""
    if (manifest := read_manifest(module)) is None:
        return True
    return (
        manifest.get("integration_type", IntegrationType.HUB)
        in _CHECKED_INTEGRATION_TYPES
        and manifest.get("quality_scale") != "internal"
    )


class BroadExceptionChecker(BaseChecker):
    """Checker for catching every exception in integrations."""

    name = "home_assistant_broad_exception"
    priority = -1
    msgs = {
        "W7470": (
            "Catch the specific exceptions instead of `%s`, only config flows "
            "and background tasks may catch every exception",
            "home-assistant-broad-exception-caught",
            (
                "Used when an integration catches `Exception`, `BaseException` "
                "or uses a bare `except:` outside a config flow or background "
                "task. Catch the exceptions the library raises instead."
            ),
        ),
    }
    options = ()

    _in_integration = False
    _task_targets: frozenset[str] = frozenset()

    def visit_module(self, node: nodes.Module) -> None:
        """Collect the task targets of the integration."""
        parsed = parse_module(node.name)
        self._in_integration = (
            parsed is not None
            and parsed.module != "config_flow"
            and _is_checked_integration_type(node)
        )
        if not self._in_integration:
            return
        if (integration_dir := get_integration_dir(node)) is not None:
            self._task_targets = _integration_task_targets(integration_dir)
        else:
            self._task_targets = frozenset(_task_targets(node))

    def visit_excepthandler(self, node: nodes.ExceptHandler) -> None:
        """Check for a broad exception handler."""
        if not self._in_integration:
            return
        if (name := _broad_exception_name(node)) is None:
            return
        if isinstance(last := node.body[-1], nodes.Raise) and last.exc is None:
            return
        frame = node.frame()
        if isinstance(frame, nodes.FunctionDef) and frame.name in self._task_targets:
            return
        if _in_while_true(node.parent) or _in_flow(node):
            return
        self.add_message(
            "home-assistant-broad-exception-caught", node=node, args=(name,)
        )


def register(linter: PyLinter) -> None:
    """Register the checker."""
    linter.register_checker(BroadExceptionChecker(linter))
