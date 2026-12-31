"""Checker for downloads that check the URL allowlist themselves.

``Config.is_allowed_external_url`` only checks the URL it gets, not the
redirects of the download. ``homeassistant.helpers.url_download`` checks both.

The checker only reports a check in an ``if`` statement that guards a download
of the same URL with ``requests`` or a Home Assistant client session. A check
without a download, for example before a library gets the URL, is valid.

``W7474`` (``home-assistant-allowlist-direct-check``)
"""

from astroid import nodes
from pylint.checkers import BaseChecker
from pylint.lint import PyLinter

from pylint_homeassistant.helpers.module_info import is_integration_module

_SESSION_FACTORIES = {"async_create_clientsession", "async_get_clientsession"}


def _url_argument(node: nodes.Call) -> nodes.Name | None:
    """Return the URL argument of *node* if it is a plain name."""
    url = node.args[0] if node.args else None
    for keyword in node.keywords:
        if keyword.arg == "url":
            url = keyword.value
    return url if isinstance(url, nodes.Name) else None


def _is_import(node: nodes.Name, module: str) -> bool:
    """Return True if *node* is only defined by an import from *module*."""
    definitions = node.lookup(node.name)[1]
    return bool(definitions) and all(
        isinstance(definition, nodes.ImportFrom)
        and definition.modname == module
        and (node.name, None) in definition.names
        for definition in definitions
    )


def _is_session(node: nodes.NodeNG) -> bool:
    """Return True if *node* creates or gets a Home Assistant client session."""
    match node:
        case nodes.Call(func=nodes.Name(name=name) as factory):
            return name in _SESSION_FACTORIES and _is_import(
                factory, "homeassistant.helpers.aiohttp_client"
            )
        case nodes.Call(
            func=nodes.Attribute(
                attrname=name, expr=nodes.Name(name="aiohttp_client") as module
            )
        ):
            return name in _SESSION_FACTORIES and _is_import(
                module, "homeassistant.helpers"
            )
    return False


def _is_http_client(node: nodes.NodeNG) -> bool:
    """Return True if *node* is ``requests`` or a Home Assistant client session."""
    if not isinstance(node, nodes.Name):
        return _is_session(node)
    definitions = node.lookup(node.name)[1]
    return bool(definitions) and all(
        _is_client_definition(definition.statement(), node.name)
        for definition in definitions
    )


def _is_client_definition(statement: nodes.NodeNG, name: str) -> bool:
    """Return True if *statement* defines *name* as an HTTP client."""
    match statement:
        case nodes.Import(names=names):
            return ("requests", None) in names and name == "requests"
        case nodes.Assign(targets=[nodes.AssignName()], value=value):
            return _is_session(value)
    return False


def _follows_redirects(node: nodes.Call) -> bool:
    """Return True if *node* has no option that can turn off redirects."""
    return not any(
        keyword.arg in {None, "allow_redirects", "max_redirects"}
        for keyword in node.keywords
    )


def _guarded_statements(node: nodes.Call) -> list[nodes.NodeNG]:
    """Return the statements that only run when the check in *node* passes.

    Only ``if check:`` and ``if not check:`` with a body that exits are known.
    """
    match node.parent:
        case nodes.If(test=test, body=body) if test is node:
            return list(body)
        case nodes.UnaryOp(
            op="not", parent=nodes.If(test=test, body=[*_, last]) as if_node
        ) if test is node.parent and isinstance(
            last, (nodes.Break, nodes.Continue, nodes.Raise, nodes.Return)
        ):
            statements = []
            sibling = if_node.next_sibling()
            while sibling is not None:
                statements.append(sibling)
                sibling = sibling.next_sibling()
            return statements
    return []


def _downloads(node: nodes.Call, checked_url: nodes.Name) -> bool:
    """Return True if *node* downloads the URL in *checked_url*."""
    match node.func:
        case nodes.Attribute(attrname="get", expr=client):
            url = _url_argument(node)
            return (
                url is not None
                and url.name == checked_url.name
                and url.lookup(url.name) == checked_url.lookup(checked_url.name)
                and _follows_redirects(node)
                and _is_http_client(client)
            )
    return False


class AllowlistDirectCheckChecker(BaseChecker):
    """Checker for downloads that check the URL allowlist themselves."""

    name = "home_assistant_allowlist_direct_check"
    priority = -1
    msgs = {
        "W7474": (
            "Use `homeassistant.helpers.url_download` to download the URL, it "
            "checks the allowlist for the URL and its redirects",
            "home-assistant-allowlist-direct-check",
            (
                "Used when an integration calls `is_allowed_external_url` and "
                "then downloads the URL with its own HTTP client. The call does "
                "not check the redirects of the download."
            ),
        ),
    }
    options = ()

    _in_integration = False

    def visit_module(self, node: nodes.Module) -> None:
        """Only check integration modules."""
        self._in_integration = is_integration_module(node.name)

    def visit_call(self, node: nodes.Call) -> None:
        """Check for a download of the URL that the call checks."""
        if not self._in_integration:
            return
        match node.func:
            case nodes.Attribute(
                attrname="is_allowed_external_url",
                expr=nodes.Attribute(attrname="config"),
            ):
                pass
            case _:
                return

        if (url := _url_argument(node)) is not None and any(
            call.scope() is node.scope() and _downloads(call, url)
            for statement in _guarded_statements(node)
            for call in statement.nodes_of_class(nodes.Call)
        ):
            self.add_message("home-assistant-allowlist-direct-check", node=node)


def register(linter: PyLinter) -> None:
    """Register the checker."""
    linter.register_checker(AllowlistDirectCheckChecker(linter))
