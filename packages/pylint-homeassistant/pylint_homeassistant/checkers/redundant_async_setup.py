"""Checker for an ``async_setup`` that does nothing.

An integration which is set up from config entries doesn't need
``async_setup``. When the module defines ``async_setup_entry``, an
``async_setup`` which only returns ``True`` has no effect and can be removed.

Without ``async_setup_entry``, the integration needs a setup function to load
at all, so an ``async_setup`` which only returns ``True`` is left alone. The
same goes for a module that also defines a synchronous ``setup``: Core calls
``async_setup`` when both exist, and ``setup`` once ``async_setup`` is removed.

``W7472`` (``home-assistant-redundant-async-setup``)
"""

from astroid import nodes
from pylint.checkers import BaseChecker
from pylint.lint import PyLinter

from pylint_homeassistant.helpers.module_info import get_module_platform


def _is_docstring(node: nodes.NodeNG) -> bool:
    """Return True if *node* is a string expression, such as a docstring."""
    return (
        isinstance(node, nodes.Expr)
        and isinstance(node.value, nodes.Const)
        and isinstance(node.value.value, str)
    )


def _only_returns_true(node: nodes.AsyncFunctionDef) -> bool:
    """Return True if the body of *node* does nothing but ``return True``."""
    body = [
        item
        for item in node.body
        if not _is_docstring(item) and not isinstance(item, nodes.Pass)
    ]
    match body:
        case [nodes.Return(value=nodes.Const(value=True))]:
            return True
    return False


class RedundantAsyncSetupChecker(BaseChecker):
    """Checker for an ``async_setup`` that only returns ``True``."""

    name = "home_assistant_redundant_async_setup"
    priority = -1
    msgs = {
        "W7472": (
            (
                "`async_setup` only returns `True` and can be removed, the "
                "integration is set up through `async_setup_entry`"
            ),
            "home-assistant-redundant-async-setup",
            (
                "Used when the `__init__.py` of an integration defines "
                "`async_setup_entry` and an `async_setup` which does nothing "
                "but return `True`."
            ),
        ),
    }
    options = ()

    def visit_module(self, node: nodes.Module) -> None:
        """Check the ``async_setup`` of an integration's ``__init__``."""
        if get_module_platform(node.name) != "__init__":
            return
        async_setup: nodes.AsyncFunctionDef | None = None
        has_setup_entry = False
        for item in node.body:
            if not isinstance(item, nodes.AsyncFunctionDef):
                continue
            if item.name == "async_setup":
                async_setup = item
            elif item.name == "async_setup_entry":
                has_setup_entry = True
        if (
            async_setup is not None
            and has_setup_entry
            # Without ``async_setup``, Core would call ``setup`` instead.
            and "setup" not in node.locals
            and _only_returns_true(async_setup)
        ):
            self.add_message("home-assistant-redundant-async-setup", node=async_setup)


def register(linter: PyLinter) -> None:
    """Register the checker."""
    linter.register_checker(RedundantAsyncSetupChecker(linter))
