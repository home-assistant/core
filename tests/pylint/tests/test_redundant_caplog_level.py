"""Tests for the redundant caplog level checker."""

import astroid
from pylint.testutils import UnittestLinter
from pylint_home_assistant.checkers.tests.redundant_caplog_level import (
    RedundantCaplogLevelChecker,
)
import pytest

from tests.pylint import assert_no_messages, walk_checker

TEST_MODULE = "tests.components.pylint_test.test_init"


@pytest.fixture(name="checker")
def checker_fixture(linter: UnittestLinter) -> RedundantCaplogLevelChecker:
    """Fixture to provide a redundant caplog level checker."""
    return RedundantCaplogLevelChecker(linter)


@pytest.mark.parametrize(
    ("code", "method"),
    [
        pytest.param(
            """
import logging

def test_something(caplog):
    caplog.set_level(logging.DEBUG)
""",
            "set_level",
            id="set_level_logging_debug",
        ),
        pytest.param(
            """
from logging import DEBUG

def test_something(caplog):
    caplog.set_level(DEBUG)
""",
            "set_level",
            id="set_level_imported_debug",
        ),
        pytest.param(
            """
def test_something(caplog):
    caplog.set_level("DEBUG")
""",
            "set_level",
            id="set_level_string_debug",
        ),
        pytest.param(
            """
import logging

def test_something(caplog):
    caplog.set_level(level=logging.DEBUG, logger=None)
""",
            "set_level",
            id="set_level_keywords_root_logger",
        ),
        pytest.param(
            """
import logging

async def test_something(caplog):
    with caplog.at_level(logging.DEBUG):
        pass
""",
            "at_level",
            id="at_level_async_test",
        ),
        pytest.param(
            """
import logging
import pytest

@pytest.fixture
def my_fixture(caplog):
    caplog.set_level(logging.DEBUG)
""",
            "set_level",
            id="fixture",
        ),
        pytest.param(
            """
import logging

def test_something(caplog):
    with caplog.at_level(logging.WARNING):
        pass
    caplog.set_level(logging.DEBUG)
""",
            "set_level",
            id="after_at_level_block",
        ),
        pytest.param(
            """
import logging

def test_something(caplog):
    with caplog.at_level(logging.DEBUG), caplog.at_level(logging.WARNING):
        pass
""",
            "at_level",
            id="same_line_before_other_level",
        ),
        pytest.param(
            """
import logging

def test_something(caplog):
    with caplog.at_level(logging.DEBUG):
        caplog.set_level(logging.DEBUG, logger="homeassistant.components.hue")
        with caplog.at_level(logging.WARNING):
            pass
""",
            "at_level",
            id="block_without_persistent_other_level",
        ),
        pytest.param(
            """
import logging

def test_something(caplog):
    def helper():
        caplog.set_level(logging.DEBUG)

    helper()
""",
            "set_level",
            id="nested_helper",
        ),
        pytest.param(
            """
import logging

if True:
    def test_something(caplog):
        caplog.set_level(logging.DEBUG)
""",
            "set_level",
            id="conditionally_defined_test",
        ),
        pytest.param(
            """
import logging

class TestSomething:
    def test_other(self, caplog):
        caplog.set_level(logging.WARNING)

    def test_something(self, caplog):
        caplog.set_level(logging.DEBUG)
""",
            "set_level",
            id="other_method_sets_other_level",
        ),
        pytest.param(
            """
import logging

def test_something(caplog, items):
    for item in items:
        caplog.set_level(logging.DEBUG)
        with caplog.at_level(logging.WARNING):
            pass
""",
            "set_level",
            id="loop_with_restored_other_level",
        ),
        pytest.param(
            """
import logging

def test_something(caplog, items):
    for item in items:
        pass
    else:
        caplog.set_level(logging.DEBUG)
    caplog.set_level(logging.WARNING)
""",
            "set_level",
            id="loop_else_runs_once",
        ),
        pytest.param(
            """
import logging

def test_something(caplog):
    logging.getLogger("homeassistant.components.hue").setLevel(logging.WARNING)
    logging.getLogger().setLevel(logging.DEBUG)
    caplog.set_level(logging.DEBUG)
""",
            "set_level",
            id="after_named_logger_or_debug_set_level",
        ),
        pytest.param(
            """
import logging

def test_something(caplog):
    caplog.set_level(logging.DEBUG)
    logging.getLogger().setLevel(logging.WARNING)
""",
            "set_level",
            id="before_root_logger_set_level",
        ),
        pytest.param(
            """
import logging

def test_something(caplog, thing):
    thing.disable()
    caplog.set_level(logging.DEBUG)
""",
            "set_level",
            id="after_unrelated_disable",
        ),
        pytest.param(
            """
import logging
import pytest

@pytest.fixture(name="restored")
def restored_fixture(caplog):
    caplog.set_level(logging.DEBUG)
""",
            "set_level",
            id="fixture_with_arguments",
        ),
    ],
)
def test_redundant_debug_level(
    linter: UnittestLinter,
    checker: RedundantCaplogLevelChecker,
    code: str,
    method: str,
) -> None:
    """Test that setting the root caplog level to DEBUG is flagged."""
    walk_checker(linter, checker, astroid.parse(code, TEST_MODULE))

    messages = linter.release_messages()
    assert len(messages) == 1
    assert messages[0].msg_id == "home-assistant-tests-redundant-caplog-level"
    assert messages[0].args == (method,)


@pytest.mark.parametrize(
    "code",
    [
        pytest.param(
            """
import logging

def test_something(caplog):
    caplog.set_level(logging.INFO)
    caplog.set_level(logging.WARNING)
    with caplog.at_level(logging.ERROR):
        pass
""",
            id="other_levels",
        ),
        pytest.param(
            """
import logging

def test_something(caplog):
    caplog.set_level(logging.DEBUG, logger="homeassistant.components.hue")
    caplog.set_level(logging.DEBUG, "homeassistant.components.hue")
    with caplog.at_level(logging.DEBUG, logger="homeassistant.components.hue"):
        pass
""",
            id="named_logger",
        ),
        pytest.param(
            """
import logging

def test_something(caplog):
    caplog.set_level(logging.WARNING)
    caplog.set_level(logging.DEBUG)
""",
            id="restores_debug",
        ),
        pytest.param(
            """
import logging

def test_something(caplog):
    with caplog.at_level(logging.WARNING):
        with caplog.at_level(logging.DEBUG):
            pass
""",
            id="nested_at_level",
        ),
        pytest.param(
            """
import logging

def test_something(caplog):
    with caplog.at_level(logging.WARNING), caplog.at_level(logging.DEBUG):
        pass
""",
            id="same_line_after_other_level",
        ),
        pytest.param(
            """
import logging

def test_something(caplog):
    caplog.set_level(logging.WARNING, logger="homeassistant.components.hue")
    caplog.set_level(logging.DEBUG)
""",
            id="restores_debug_after_named_logger_set_level",
        ),
        pytest.param(
            """
import logging

def test_something(caplog):
    with caplog.at_level(logging.WARNING, logger="homeassistant.components.hue"):
        caplog.set_level(logging.DEBUG)
""",
            id="inside_named_logger_at_level",
        ),
        pytest.param(
            """
import logging

def test_something(caplog):
    with caplog.at_level(logging.DEBUG):
        caplog.set_level(logging.WARNING)
    assert "debug message" in caplog.text
""",
            id="block_undoes_set_level",
        ),
        pytest.param(
            """
import logging

def test_something(caplog):
    with caplog.at_level(logging.DEBUG):
        caplog.set_level(logging.WARNING, logger="homeassistant.components.hue")
""",
            id="block_undoes_named_logger_set_level",
        ),
        pytest.param(
            """
import logging

def test_something(caplog):
    caplog.set_level(logging.WARNING)

    def helper():
        caplog.set_level(logging.DEBUG)

    helper()
""",
            id="nested_helper_after_other_level",
        ),
        pytest.param(
            """
import logging

def test_something(caplog):
    caplog.set_level(logging.WARNING)

    class Helper:
        def restore(self):
            caplog.set_level(logging.DEBUG)

    Helper().restore()
""",
            id="class_method_after_other_level",
        ),
        pytest.param(
            """
import logging

def test_something(caplog, items):
    for item in items:
        caplog.set_level(logging.DEBUG)
        caplog.set_level(logging.WARNING)
""",
            id="for_loop_sets_other_level_later",
        ),
        pytest.param(
            """
import logging

def test_something(caplog, items):
    while items:
        with caplog.at_level(logging.DEBUG):
            pass
        caplog.set_level(logging.WARNING)
""",
            id="while_loop_sets_other_level_later",
        ),
        pytest.param(
            """
import logging

def test_something(caplog):
    context = caplog.at_level(logging.DEBUG)
    with context:
        caplog.set_level(logging.WARNING)
""",
            id="stored_at_level_context",
        ),
        pytest.param(
            """
import contextlib
import logging

def test_something(caplog):
    with contextlib.ExitStack() as stack:
        stack.enter_context(caplog.at_level(logging.DEBUG))
        caplog.set_level(logging.WARNING)
""",
            id="exit_stack_at_level_context",
        ),
        pytest.param(
            """
import logging

def test_something(caplog):
    logging.getLogger().setLevel(logging.WARNING)
    caplog.set_level(logging.DEBUG)
""",
            id="after_root_logger_set_level",
        ),
        pytest.param(
            """
import logging

def test_something(caplog):
    logging.root.setLevel(logging.WARNING)
    caplog.set_level(logging.DEBUG)
""",
            id="after_logging_root_set_level",
        ),
        pytest.param(
            """
import logging

def test_something(caplog):
    logging.disable(logging.INFO)
    caplog.set_level(logging.DEBUG)
""",
            id="after_logging_disable",
        ),
        pytest.param(
            """
import logging

def test_something(caplog):
    with caplog.at_level(logging.DEBUG):
        logging.getLogger().setLevel(logging.WARNING)
""",
            id="block_undoes_root_logger_set_level",
        ),
        pytest.param(
            """
import logging

def test_something(caplog, items):
    for item in items:
        caplog.set_level(logging.DEBUG)
        logging.getLogger().setLevel(logging.WARNING)
""",
            id="loop_sets_root_logger_level_later",
        ),
        pytest.param(
            """
from logging import DEBUG, INFO, disable

def test_something(caplog):
    disable(INFO)
    caplog.set_level(DEBUG)
""",
            id="after_imported_logging_disable",
        ),
        pytest.param(
            """
import logging as log

def test_something(caplog):
    log.disable(log.INFO)
    caplog.set_level(log.DEBUG)
""",
            id="after_aliased_logging_disable",
        ),
        pytest.param(
            """
import contextlib
import logging

def test_something(caplog):
    with contextlib.ExitStack() as stack:
        stack.enter_context(caplog.at_level(logging.WARNING))
        caplog.set_level(logging.DEBUG)
""",
            id="after_exit_stack_other_level",
        ),
        pytest.param(
            """
import logging

def test_something(caplog):
    context = caplog.at_level(logging.WARNING)
    with context:
        caplog.set_level(logging.DEBUG)
""",
            id="after_stored_other_level_context",
        ),
        pytest.param(
            """
import logging

caplog.set_level(logging.DEBUG)
""",
            id="module_level",
        ),
        pytest.param(
            """
import logging

def restore_debug(caplog):
    caplog.set_level(logging.DEBUG)

def test_something(caplog):
    caplog.set_level(logging.WARNING)
    restore_debug(caplog)
""",
            id="module_level_helper",
        ),
        pytest.param(
            """
import logging

async def _restore_debug(caplog):
    with caplog.at_level(logging.DEBUG):
        pass
""",
            id="async_module_level_helper",
        ),
        pytest.param(
            """
import logging

class TestSomething:
    def _restore_debug(self, caplog):
        caplog.set_level(logging.DEBUG)
""",
            id="helper_method",
        ),
        pytest.param(
            """
import logging

def restore_debug(caplog):
    def inner():
        caplog.set_level(logging.DEBUG)

    inner()
""",
            id="nested_in_helper",
        ),
        pytest.param(
            """
import logging

def test_something(caplog):
    caplog.set_level(logging.DEBUG, **{"logger": "homeassistant.components.hue"})
    with caplog.at_level(
        logging.DEBUG, **{"logger": "homeassistant.components.hue"}
    ):
        pass
""",
            id="unpacked_keywords",
        ),
        pytest.param(
            """
import logging

def test_something(caplog):
    caplog.set_level(**{"level": logging.WARNING})
    caplog.set_level(logging.DEBUG)
""",
            id="restores_debug_after_unpacked_level",
        ),
        pytest.param(
            """
def test_something(caplog, level):
    with caplog.at_level(level):
        pass
""",
            id="unknown_level",
        ),
        pytest.param(
            """
import logging

def test_something(other):
    other.set_level(logging.DEBUG)
""",
            id="not_caplog",
        ),
    ],
)
def test_no_warning(
    linter: UnittestLinter,
    checker: RedundantCaplogLevelChecker,
    code: str,
) -> None:
    """Test cases that should not be flagged."""
    with assert_no_messages(linter):
        walk_checker(linter, checker, astroid.parse(code, TEST_MODULE))


def test_not_test_module(
    linter: UnittestLinter,
    checker: RedundantCaplogLevelChecker,
) -> None:
    """Test that non-test modules are ignored."""
    code = """
import logging

def setup(caplog):
    caplog.set_level(logging.DEBUG)
"""
    with assert_no_messages(linter):
        walk_checker(
            linter, checker, astroid.parse(code, "homeassistant.components.hue")
        )
