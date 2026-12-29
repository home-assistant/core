"""Tests for the store owner checker."""

import astroid
from pylint.testutils import MessageTest, UnittestLinter
from pylint_homeassistant.checkers.store_owner import StoreOwnerChecker
import pytest

from . import assert_adds_messages, assert_no_messages, walk_checker

# Pre-load so astroid can resolve Store in parsed snippets
astroid.MANAGER.ast_from_module_name("homeassistant.helpers.storage")

_MODULE = "homeassistant.components.test_int.store"


@pytest.fixture(name="checker")
def checker_fixture(linter: UnittestLinter) -> StoreOwnerChecker:
    """Fixture to provide a store owner checker."""
    return StoreOwnerChecker(linter)


@pytest.mark.parametrize(
    ("code", "module_name"),
    [
        pytest.param(
            """
from homeassistant.helpers.storage import Store

Store(hass, 1, "test", owner=DOMAIN)
Store[dict[str, str]](hass, 1, "test", owner=entry)
""",
            _MODULE,
            id="owner",
        ),
        pytest.param(
            """
from homeassistant.helpers.storage import Store

Store(hass, 1, "test", **kwargs)
""",
            _MODULE,
            id="kwargs",
        ),
        pytest.param(
            """
from homeassistant.helpers.storage import Store

class MyStore(Store[dict[str, str]]):
    def __init__(self, hass):
        super().__init__(hass, 1, "test", owner=DOMAIN)

class MyChildStore(MyStore):
    def __init__(self, hass):
        super().__init__(hass)

MyStore(hass)
MyChildStore(hass)
""",
            _MODULE,
            id="subclass_init_sets_owner",
        ),
        pytest.param(
            """
class Store:
    def __init__(self, hass, version, key):
        super().__init__()

Store(hass, 1, "test")
""",
            _MODULE,
            id="other_store_class",
        ),
        pytest.param(
            """
from homeassistant.helpers.storage import Store

Store(hass, 1, "test")
""",
            "tests.components.test_int.test_store",
            id="tests",
        ),
    ],
)
def test_no_warning(
    linter: UnittestLinter, checker: StoreOwnerChecker, code: str, module_name: str
) -> None:
    """Test cases that should not trigger a warning."""
    root = astroid.parse(code, module_name)

    with assert_no_messages(linter):
        walk_checker(linter, checker, root)


@pytest.mark.parametrize(
    "module_name",
    [
        pytest.param(_MODULE, id="integration"),
        pytest.param("homeassistant.helpers.test_registry", id="core"),
    ],
)
@pytest.mark.parametrize(
    "code",
    [
        pytest.param(
            """
from homeassistant.helpers.storage import Store

Store(hass, 1, "test") #@
""",
            id="store",
        ),
        pytest.param(
            """
from homeassistant.helpers.storage import Store

Store(hass, 1, "test", owner=None) #@
""",
            id="owner_none",
        ),
        pytest.param(
            """
from homeassistant.helpers.storage import Store

Store(hass, 1, "test", **kwargs, owner=None) #@
""",
            id="owner_none_after_kwargs",
        ),
        pytest.param(
            """
from homeassistant.helpers import storage

storage.Store[dict[str, str]](hass, 1, "test") #@
""",
            id="subscript",
        ),
        pytest.param(
            """
from homeassistant.helpers.storage import Store

class MyStore(Store[dict[str, str]]):
    pass

MyStore(hass, 1, "test") #@
""",
            id="subclass_without_init",
        ),
        pytest.param(
            """
from homeassistant.helpers.storage import Store

class MyStore(Store[dict[str, str]]):
    def __init__(self, hass):
        super().__init__(hass, 1, "test") #@

MyStore(hass)
""",
            id="subclass_init",
        ),
    ],
)
def test_missing_owner(
    linter: UnittestLinter, checker: StoreOwnerChecker, code: str, module_name: str
) -> None:
    """Test a store without an owner is flagged."""
    call = astroid.extract_node(code, module_name)

    with assert_adds_messages(
        linter,
        MessageTest(
            msg_id="home-assistant-store-missing-owner",
            node=call,
            line=call.lineno,
            col_offset=call.col_offset,
            end_line=call.end_lineno,
            end_col_offset=call.end_col_offset,
        ),
    ):
        walk_checker(linter, checker, call.root())
