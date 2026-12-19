"""Tests for the redundant async_setup checker."""

import astroid
from astroid import nodes
from pylint.testutils import MessageTest, UnittestLinter
from pylint_homeassistant.checkers.redundant_async_setup import (
    RedundantAsyncSetupChecker,
)
import pytest

from . import assert_adds_messages, assert_no_messages, walk_checker

_INIT_MODULE = "homeassistant.components.test_int"
_MSG_ID = "home-assistant-redundant-async-setup"


@pytest.fixture(name="checker")
def checker_fixture(linter: UnittestLinter) -> RedundantAsyncSetupChecker:
    """Fixture to provide the redundant async_setup checker."""
    return RedundantAsyncSetupChecker(linter)


@pytest.mark.parametrize(
    "code",
    [
        pytest.param(
            '''
async def async_setup(hass, config):
    """Set up the component."""
    return True

async def async_setup_entry(hass, entry):
    return True
''',
            id="docstring_and_return_true",
        ),
        pytest.param(
            """
async def async_setup_entry(hass, entry):
    return True

async def async_setup(hass, config):
    return True
""",
            id="defined_after_setup_entry",
        ),
        pytest.param(
            """
async def async_setup(hass, config):
    pass
    return True

async def async_setup_entry(hass, entry):
    return True
""",
            id="pass_and_return_true",
        ),
    ],
)
def test_redundant_async_setup(
    linter: UnittestLinter, checker: RedundantAsyncSetupChecker, code: str
) -> None:
    """Test an ``async_setup`` that only returns ``True`` is flagged."""
    root_node = astroid.parse(code, _INIT_MODULE)
    async_setup = next(
        func
        for func in root_node.nodes_of_class(nodes.AsyncFunctionDef)
        if func.name == "async_setup"
    )
    with assert_adds_messages(
        linter,
        MessageTest(
            msg_id=_MSG_ID,
            node=async_setup,
            line=async_setup.lineno,
            col_offset=async_setup.col_offset,
            end_line=async_setup.lineno,
            end_col_offset=async_setup.col_offset + len("async def async_setup"),
        ),
    ):
        walk_checker(linter, checker, root_node)


@pytest.mark.parametrize(
    ("code", "module_name"),
    [
        pytest.param(
            '''
async def async_setup(hass, config):
    """Set up the component."""
    return True
''',
            _INIT_MODULE,
            id="no_setup_entry",
        ),
        pytest.param(
            '''
async def async_setup(hass, config):
    """Set up the component."""
    async_setup_services(hass)
    return True

async def async_setup_entry(hass, entry):
    return True
''',
            _INIT_MODULE,
            id="sets_up_services",
        ),
        pytest.param(
            """
async def async_setup(hass, config):
    return False

async def async_setup_entry(hass, entry):
    return True
""",
            _INIT_MODULE,
            id="returns_false",
        ),
        pytest.param(
            """
async def async_setup(hass, config):
    return hass.data is not None

async def async_setup_entry(hass, entry):
    return True
""",
            _INIT_MODULE,
            id="returns_expression",
        ),
        pytest.param(
            """
async def async_setup_entry(hass, entry):
    return True
""",
            _INIT_MODULE,
            id="no_async_setup",
        ),
        pytest.param(
            """
async def async_setup(hass, config):
    return True

def setup(hass, config):
    return False

async def async_setup_entry(hass, entry):
    return True
""",
            _INIT_MODULE,
            id="also_defines_setup",
        ),
        pytest.param(
            """
from .legacy import setup

async def async_setup(hass, config):
    return True

async def async_setup_entry(hass, entry):
    return True
""",
            _INIT_MODULE,
            id="imports_setup",
        ),
        pytest.param(
            """
async def async_setup(hass, config):
    return True

async def async_setup_entry(hass, entry):
    return True
""",
            "homeassistant.components.test_int.sensor",
            id="platform_module",
        ),
        pytest.param(
            """
async def async_setup(hass, config):
    return True

async def async_setup_entry(hass, entry):
    return True
""",
            "homeassistant.helpers.test",
            id="not_an_integration",
        ),
    ],
)
def test_no_message(
    linter: UnittestLinter,
    checker: RedundantAsyncSetupChecker,
    code: str,
    module_name: str,
) -> None:
    """Test cases that should not be flagged."""
    root_node = astroid.parse(code, module_name)
    with assert_no_messages(linter):
        walk_checker(linter, checker, root_node)
