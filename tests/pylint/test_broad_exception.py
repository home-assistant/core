"""Tests for the broad exception checker."""

from collections.abc import Generator
import json
from pathlib import Path

import astroid
from pylint.testutils import MessageTest, UnittestLinter
from pylint_homeassistant.checkers.broad_exception import BroadExceptionChecker
from pylint_homeassistant.helpers.integration import clear_caches
import pytest

from . import assert_adds_messages, assert_no_messages, walk_checker

# Pre-load so astroid can resolve the flow base classes in parsed snippets
astroid.MANAGER.ast_from_module_name("homeassistant.config_entries")
astroid.MANAGER.ast_from_module_name("homeassistant.components.repairs")

_MODULE = "homeassistant.components.test_int.coordinator"


@pytest.fixture(name="checker")
def checker_fixture(linter: UnittestLinter) -> BroadExceptionChecker:
    """Fixture to provide a broad exception checker."""
    return BroadExceptionChecker(linter)


@pytest.fixture(autouse=True)
def clear_caches_fixture() -> Generator[None]:
    """Clear the manifest cache between tests."""
    clear_caches()
    yield
    clear_caches()


@pytest.mark.parametrize(
    ("code", "module_name"),
    [
        pytest.param(
            """
async def validate_input(hass, data):
    try:
        await connect(data)
    except Exception:
        return {"base": "unknown"}
""",
            "homeassistant.components.test_int.config_flow",
            id="config_flow_module",
        ),
        pytest.param(
            """
from homeassistant.config_entries import OptionsFlow

class TestOptionsFlow(OptionsFlow):
    async def async_step_init(self, user_input=None):
        try:
            await connect()
        except Exception:
            errors = {"base": "unknown"}
""",
            "homeassistant.components.test_int.options",
            id="options_flow_class",
        ),
        pytest.param(
            """
from homeassistant.config_entries import ConfigSubentryFlow

class TestSubentryFlow(ConfigSubentryFlow):
    async def async_step_user(self, user_input=None):
        try:
            await connect()
        except Exception:
            errors = {"base": "unknown"}
""",
            "homeassistant.components.test_int.subentry_flow",
            id="subentry_flow_class",
        ),
        pytest.param(
            """
from homeassistant.components.repairs import RepairsFlow

class TestRepairFlow(RepairsFlow):
    async def async_step_confirm(self, user_input=None):
        try:
            await fix()
        except Exception:
            return self.async_abort(reason="unknown")
""",
            "homeassistant.components.test_int.repairs",
            id="repair_flow_class",
        ),
        pytest.param(
            """
class Listener:
    def start(self):
        self.hass.async_create_task(self._listen())

    async def _listen(self):
        try:
            await self.client.listen()
        except Exception:
            _LOGGER.exception("Listening failed")
""",
            _MODULE,
            id="hass_async_create_task",
        ),
        pytest.param(
            """
class Listener:
    def start(self):
        self.hass.async_create_background_task(self._listen(), "listen")

    async def _listen(self):
        try:
            await self.client.listen()
        except Exception:
            _LOGGER.exception("Listening failed")
""",
            _MODULE,
            id="hass_async_create_background_task",
        ),
        pytest.param(
            """
async def async_setup_entry(hass, entry):
    entry.async_create_background_task(hass, listen(entry), "listen")

async def listen(entry):
    try:
        await entry.runtime_data.listen()
    except Exception:
        _LOGGER.exception("Listening failed")
""",
            "homeassistant.components.test_int",
            id="entry_async_create_background_task",
        ),
        pytest.param(
            """
import asyncio

async def start():
    asyncio.create_task(listen())

async def listen():
    try:
        await client.listen()
    except Exception:
        _LOGGER.exception("Listening failed")
""",
            _MODULE,
            id="asyncio_create_task",
        ),
        pytest.param(
            """
import threading

def start():
    threading.Thread(target=listen, daemon=True).start()

def listen():
    try:
        client.listen()
    except Exception:
        _LOGGER.exception("Listening failed")
""",
            _MODULE,
            id="thread_target",
        ),
        pytest.param(
            """
async def listen():
    while True:
        try:
            await client.listen()
        except Exception:
            _LOGGER.exception("Listening failed, reconnecting")
        await asyncio.sleep(10)
""",
            _MODULE,
            id="while_true_loop",
        ),
        pytest.param(
            """
async def update():
    try:
        await client.update()
    except Exception:
        await client.close()
        raise
""",
            _MODULE,
            id="bare_reraise",
        ),
        pytest.param(
            """
from homeassistant.helpers.update_coordinator import UpdateFailed

async def update():
    try:
        await client.update()
    except (ConnectionError, TimeoutError) as err:
        raise UpdateFailed from err
""",
            _MODULE,
            id="specific_exceptions",
        ),
        pytest.param(
            """
async def update():
    try:
        await client.update()
    except Exception as err:
        raise UpdateFailed from err
""",
            "tests.components.test_int.test_coordinator",
            id="not_an_integration_module",
        ),
    ],
)
def test_no_warning(
    linter: UnittestLinter,
    checker: BroadExceptionChecker,
    code: str,
    module_name: str,
) -> None:
    """Test cases that should not trigger a warning."""
    root = astroid.parse(code, module_name)

    with assert_no_messages(linter):
        walk_checker(linter, checker, root)


@pytest.mark.parametrize(
    ("code", "exception"),
    [
        pytest.param(
            """
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

class TestCoordinator(DataUpdateCoordinator):
    async def _async_update_data(self):
        try:
            return await self.client.update()
        except Exception as err:
            raise UpdateFailed from err
""",
            "Exception",
            id="coordinator",
        ),
        pytest.param(
            """
from homeassistant.exceptions import HomeAssistantError

class TestEntity:
    async def async_turn_on(self, **kwargs):
        try:
            await self.device.turn_on()
        except HomeAssistantError:
            raise
        except Exception as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="control_failed"
            ) from err
""",
            "Exception",
            id="entity",
        ),
        pytest.param(
            """
async def async_setup_entry(hass, entry):
    try:
        await connect()
    except BaseException:
        return False
""",
            "BaseException",
            id="base_exception",
        ),
        pytest.param(
            """
def update():
    try:
        client.update()
    except:
        pass
""",
            "bare except",
            id="bare_except",
        ),
        pytest.param(
            """
def update():
    try:
        client.update()
    except (OSError, Exception):
        _LOGGER.exception("Update failed")
""",
            "Exception",
            id="tuple",
        ),
        pytest.param(
            """
async def listen():
    while self.retries < 3:
        try:
            await client.listen()
        except Exception:
            self.retries += 1
""",
            "Exception",
            id="while_condition",
        ),
        pytest.param(
            """
class Listener:
    def start(self):
        self.hass.async_create_task(self._listen())

    async def _listen(self):
        self.client.subscribe(self._on_message)

    def _on_message(self, message):
        try:
            self.handle(message)
        except Exception:
            _LOGGER.exception("Handling failed")
""",
            "Exception",
            id="callback_called_from_task",
        ),
    ],
)
def test_warning(
    linter: UnittestLinter,
    checker: BroadExceptionChecker,
    code: str,
    exception: str,
) -> None:
    """Test cases that should trigger a warning."""
    root = astroid.parse(code, _MODULE)
    handler = next(
        node
        for node in root.nodes_of_class(astroid.nodes.ExceptHandler)
        if node.type is None or "Exception" in node.type.as_string()
    )

    with assert_adds_messages(
        linter,
        MessageTest(
            msg_id="home-assistant-broad-exception-caught",
            node=handler,
            args=(exception,),
            line=handler.lineno,
            col_offset=handler.col_offset,
            end_line=handler.end_lineno,
            end_col_offset=handler.end_col_offset,
        ),
    ):
        walk_checker(linter, checker, root)


_UPDATE_CODE = """
async def update():
    try:
        await client.update()
    except Exception as err:
        raise UpdateFailed from err
"""


def _parse_in_integration(
    tmp_path: Path, code: str, manifest: dict, init_code: str = ""
) -> astroid.nodes.Module:
    """Parse *code* as the coordinator module of an integration on disk."""
    integration_dir = tmp_path / "homeassistant" / "components" / "test_int"
    integration_dir.mkdir(parents=True)
    (integration_dir / "manifest.json").write_text(json.dumps(manifest))
    (integration_dir / "__init__.py").write_text(init_code)
    (integration_dir / "coordinator.py").write_text(code)
    root = astroid.parse(code, _MODULE)
    root.file = str(integration_dir / "coordinator.py")
    return root


@pytest.mark.parametrize(
    "manifest",
    [
        pytest.param({"integration_type": "system"}, id="system"),
        pytest.param({"integration_type": "entity"}, id="entity"),
        pytest.param({"integration_type": "helper"}, id="helper"),
        pytest.param(
            {"integration_type": "hub", "quality_scale": "internal"}, id="internal"
        ),
    ],
)
def test_framework_integration_not_checked(
    linter: UnittestLinter,
    checker: BroadExceptionChecker,
    tmp_path: Path,
    manifest: dict,
) -> None:
    """Test framework integrations are not checked."""
    root = _parse_in_integration(tmp_path, _UPDATE_CODE, manifest)

    with assert_no_messages(linter):
        walk_checker(linter, checker, root)


@pytest.mark.parametrize(
    "manifest",
    [
        pytest.param({"integration_type": "device"}, id="device"),
        pytest.param({"integration_type": "hub"}, id="hub"),
        pytest.param({"integration_type": "service"}, id="service"),
        pytest.param({}, id="default_hub"),
    ],
)
def test_library_integration_checked(
    linter: UnittestLinter,
    checker: BroadExceptionChecker,
    tmp_path: Path,
    manifest: dict,
) -> None:
    """Test integrations that wrap a library are checked."""
    root = _parse_in_integration(tmp_path, _UPDATE_CODE, manifest)
    handler = next(root.nodes_of_class(astroid.nodes.ExceptHandler))

    with assert_adds_messages(
        linter,
        MessageTest(
            msg_id="home-assistant-broad-exception-caught",
            node=handler,
            args=("Exception",),
            line=handler.lineno,
            col_offset=handler.col_offset,
            end_line=handler.end_lineno,
            end_col_offset=handler.end_col_offset,
        ),
    ):
        walk_checker(linter, checker, root)


def test_task_created_in_other_module(
    linter: UnittestLinter, checker: BroadExceptionChecker, tmp_path: Path
) -> None:
    """Test a function started as a task by another module is a task."""
    root = _parse_in_integration(
        tmp_path,
        """
class TestCoordinator:
    async def listen(self):
        try:
            await self.client.listen()
        except Exception:
            _LOGGER.exception("Listening failed")
""",
        {"integration_type": "hub"},
        init_code="""
async def async_setup_entry(hass, entry):
    entry.async_create_background_task(hass, coordinator.listen(), "listen")
""",
    )

    with assert_no_messages(linter):
        walk_checker(linter, checker, root)
