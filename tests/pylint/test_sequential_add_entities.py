"""Tests for the sequential add entities checker."""

import astroid
from pylint.testutils import UnittestLinter
from pylint_home_assistant.checkers.sequential_add_entities import (
    SequentialAddEntitiesChecker,
)
import pytest

from . import assert_no_messages, walk_checker

INTEGRATION_MODULE = "homeassistant.components.test_integration.sensor"


@pytest.fixture(name="add_entities_checker")
def add_entities_checker_fixture(
    linter: UnittestLinter,
) -> SequentialAddEntitiesChecker:
    """Fixture to provide a sequential add entities checker."""
    return SequentialAddEntitiesChecker(linter)


@pytest.mark.parametrize(
    ("code", "module_name"),
    [
        pytest.param(
            """
async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([SensorA(), SensorB()])
""",
            INTEGRATION_MODULE,
            id="single_call",
        ),
        pytest.param(
            """
async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([SensorA()])
    await coordinator.async_refresh()
    async_add_entities([SensorB()])
""",
            INTEGRATION_MODULE,
            id="separated_by_await",
        ),
        pytest.param(
            """
async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([SensorA()])
    if not entry.data["extra"]:
        return
    async_add_entities([SensorB()])
""",
            INTEGRATION_MODULE,
            id="separated_by_early_return",
        ),
        pytest.param(
            """
async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([SensorA()])
    if await coordinator.async_has_extra():
        async_add_entities([SensorB()])
""",
            INTEGRATION_MODULE,
            id="condition_with_await",
        ),
        pytest.param(
            """
async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([SensorA()])
    if entry.data["extra"]:
        await coordinator.async_refresh()
        async_add_entities([SensorB()])
""",
            INTEGRATION_MODULE,
            id="await_in_branch_before_call",
        ),
        pytest.param(
            """
async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([SensorA()])
    async with lock:
        pass
    async_add_entities([SensorB()])
""",
            INTEGRATION_MODULE,
            id="separated_by_async_with",
        ),
        pytest.param(
            """
async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([SensorA()])
    async for device in coordinator.async_devices():
        entities.append(SensorB(device))
    async_add_entities(entities)
""",
            INTEGRATION_MODULE,
            id="separated_by_async_for",
        ),
        pytest.param(
            """
async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([SensorA()])
    entities = [SensorB(device) async for device in coordinator.async_devices()]
    async_add_entities(entities)
""",
            INTEGRATION_MODULE,
            id="separated_by_async_comprehension",
        ),
        pytest.param(
            """
async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([SensorA()])

    def helper(value=await coordinator.async_refresh()):
        return value

    async_add_entities([SensorB()])
""",
            INTEGRATION_MODULE,
            id="separated_by_await_in_default",
        ),
        pytest.param(
            """
async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([SensorA()])

    @register(await coordinator.async_refresh())
    def helper():
        pass

    async_add_entities([SensorB()])
""",
            INTEGRATION_MODULE,
            id="separated_by_await_in_decorator",
        ),
        pytest.param(
            """
async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([SensorA()])
    if entry.data["extra"]:

        def helper(value=await coordinator.async_refresh()):
            return value

    async_add_entities([SensorB()])
""",
            INTEGRATION_MODULE,
            id="separated_by_await_in_nested_default",
        ),
        pytest.param(
            """
async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([SensorA()], config_subentry_id=subentry_id)
    subentry_id = "other"
    async_add_entities([SensorB()], config_subentry_id=subentry_id)
""",
            INTEGRATION_MODULE,
            id="argument_reassigned",
        ),
        pytest.param(
            """
async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([SensorA()], config_subentry_id=subentry.subentry_id)
    if entry.data["extra"]:
        subentry = entry.subentries["other"]
        async_add_entities([SensorB()], config_subentry_id=subentry.subentry_id)
""",
            INTEGRATION_MODULE,
            id="argument_reassigned_in_branch",
        ),
        pytest.param(
            """
async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([SensorA()], config_subentry_id=subentry_id)
    with suppress(KeyError) as subentry_id:
        async_add_entities([SensorB()], config_subentry_id=subentry_id)
""",
            INTEGRATION_MODULE,
            id="argument_reassigned_by_with",
        ),
        pytest.param(
            """
async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([SensorA()], config_subentry_id=subentry.subentry_id)

    class Helper:
        subentry.subentry_id = "other"

    async_add_entities([SensorB()], config_subentry_id=subentry.subentry_id)
""",
            INTEGRATION_MODULE,
            id="argument_changed_in_class_body",
        ),
        pytest.param(
            """
async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([SensorA()], config_subentry_id=subentry_id)
    from .const import OTHER_SUBENTRY_ID as subentry_id
    async_add_entities([SensorB()], config_subentry_id=subentry_id)
""",
            INTEGRATION_MODULE,
            id="argument_rebound_by_import",
        ),
        pytest.param(
            """
async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([SensorA()], config_subentry_id=subentry_id)
    import subentry_id
    async_add_entities([SensorB()], config_subentry_id=subentry_id)
""",
            INTEGRATION_MODULE,
            id="argument_rebound_by_plain_import",
        ),
        pytest.param(
            """
async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([SensorA()], config_subentry_id=subentry_id)

    def subentry_id():
        pass

    async_add_entities([SensorB()], config_subentry_id=subentry_id)
""",
            INTEGRATION_MODULE,
            id="argument_rebound_by_function_definition",
        ),
        pytest.param(
            """
async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([SensorA()], config_subentry_id=subentry_id)

    class subentry_id:
        pass

    async_add_entities([SensorB()], config_subentry_id=subentry_id)
""",
            INTEGRATION_MODULE,
            id="argument_rebound_by_class_definition",
        ),
        pytest.param(
            """
async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([SensorA()])
    async_add_entities(await coordinator.async_get_entities())
""",
            INTEGRATION_MODULE,
            id="await_in_call",
        ),
        pytest.param(
            """
async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([SensorA()])
    if entry.data["extra"]:
        async_add_entities(await coordinator.async_get_entities())
""",
            INTEGRATION_MODULE,
            id="await_in_nested_call",
        ),
        pytest.param(
            """
async def async_setup_entry(hass, entry, async_add_entities):
    if entry.data["extra"]:
        async_add_entities([SensorA()])
    async_add_entities([SensorB()])
""",
            INTEGRATION_MODULE,
            id="call_after_branch",
        ),
        pytest.param(
            """
async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([SensorA()])
    for device in coordinator.data.devices:
        async_add_entities([SensorB(device)])
""",
            INTEGRATION_MODULE,
            id="call_in_loop",
        ),
        pytest.param(
            """
async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([SensorA()])
    async with lock:
        async_add_entities([SensorB()])
""",
            INTEGRATION_MODULE,
            id="inside_async_with",
        ),
        pytest.param(
            """
async def async_setup_entry(hass, entry, async_add_entities):
    try:
        async_add_entities([SensorA()])
    except ValueError:
        async_add_entities([SensorB()])
""",
            INTEGRATION_MODULE,
            id="call_in_except_handler",
        ),
        pytest.param(
            """
async def async_setup_entry(hass, entry, async_add_entities):
    for subentry_id, subentry in entry.subentries.items():
        async_add_entities([SensorA(subentry)], config_subentry_id=subentry_id)
""",
            INTEGRATION_MODULE,
            id="subentry_loop",
        ),
        pytest.param(
            """
async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([SensorA()], config_subentry_id="subentry_1")
    async_add_entities([SensorB()], config_subentry_id="subentry_2")
""",
            INTEGRATION_MODULE,
            id="different_subentries",
        ),
        pytest.param(
            """
async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([SensorA()])
    async_add_entities([SensorB()], config_subentry_id="subentry_1")
""",
            INTEGRATION_MODULE,
            id="entry_and_subentry",
        ),
        pytest.param(
            """
async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([SensorA()])
    async_add_entities([SensorB()], update_before_add=True)
""",
            INTEGRATION_MODULE,
            id="different_update_before_add",
        ),
        pytest.param(
            """
async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([SensorA()], True)
    async_add_entities([SensorB()], False)
""",
            INTEGRATION_MODULE,
            id="different_positional_update_before_add",
        ),
        pytest.param(
            """
async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([SensorA()], True)
    async_add_entities([SensorB()])
""",
            INTEGRATION_MODULE,
            id="positional_update_before_add_and_omitted",
        ),
        pytest.param(
            """
async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities(*args)
    async_add_entities(*args)
""",
            INTEGRATION_MODULE,
            id="unpacked_arguments",
        ),
        pytest.param(
            """
async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([SensorA()], config_subentry_id=next(subentry_ids))
    async_add_entities([SensorB()], config_subentry_id=next(subentry_ids))
""",
            INTEGRATION_MODULE,
            id="keyword_argument_with_call",
        ),
        pytest.param(
            """
async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([SensorA()], should_update())
    async_add_entities([SensorB()], should_update())
""",
            INTEGRATION_MODULE,
            id="positional_argument_with_call",
        ),
        pytest.param(
            """
async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([SensorA()], **kwargs)
    async_add_entities([SensorB()], **kwargs)
""",
            INTEGRATION_MODULE,
            id="unpacked_keywords",
        ),
        pytest.param(
            """
async def async_setup_entry(hass, entry, async_add_entities):
    def add_entities():
        async_add_entities([SensorA()])

    add_entities()
    add_entities()
""",
            INTEGRATION_MODULE,
            id="local_helper_function",
        ),
        pytest.param(
            """
async def async_setup_entry(hass, entry, async_add_entities):
    def helper(add_entities):
        add_entities([SensorA()])
        add_entities([SensorB()])
""",
            INTEGRATION_MODULE,
            id="nested_function_shadowing_parameter",
        ),
        pytest.param(
            """
def _add_sensors(async_add_entities):
    async_add_entities([SensorA()])
    async_add_entities([SensorB()])
""",
            INTEGRATION_MODULE,
            id="not_platform_setup_function",
        ),
        pytest.param(
            """
async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([SensorA()])
    async_add_entities([SensorB()])
""",
            "tests.components.test_integration.test_sensor",
            id="not_integration_module",
        ),
    ],
)
def test_no_warning(
    linter: UnittestLinter,
    add_entities_checker: SequentialAddEntitiesChecker,
    code: str,
    module_name: str,
) -> None:
    """Test cases that should not trigger a warning."""
    root_node = astroid.parse(code, module_name)

    with assert_no_messages(linter):
        walk_checker(linter, add_entities_checker, root_node)


@pytest.mark.parametrize(
    ("code", "expected_lines", "callback_name"),
    [
        pytest.param(
            """
async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([SensorA()])
    async_add_entities([SensorB()])
""",
            [4],
            "async_add_entities",
            id="two_sequential",
        ),
        pytest.param(
            """
async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([SensorA()])
    async_add_entities([SensorB()])
    async_add_entities([SensorC()])
""",
            [4, 5],
            "async_add_entities",
            id="three_sequential",
        ),
        pytest.param(
            """
async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([SensorA()], config_subentry_id="subentry_1")
    async_add_entities([SensorB()], config_subentry_id="subentry_1")
""",
            [4],
            "async_add_entities",
            id="same_subentry",
        ),
        pytest.param(
            """
async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([SensorA()], True)
    async_add_entities([SensorB()], update_before_add=True)
""",
            [4],
            "async_add_entities",
            id="same_update_before_add_positional_and_keyword",
        ),
        pytest.param(
            """
async def async_setup_entry(hass, entry, async_add_entities):
    for subentry_id, subentry in entry.subentries.items():
        async_add_entities([SensorA(subentry)], config_subentry_id=subentry_id)
        async_add_entities([SensorB(subentry)], config_subentry_id=subentry_id)
""",
            [5],
            "async_add_entities",
            id="same_subentry_in_loop",
        ),
        pytest.param(
            """
async def async_setup_entry(hass, entry, async_add_entities):
    if entry.data["extra"]:
        async_add_entities([SensorA()])
        async_add_entities([SensorB()])
""",
            [5],
            "async_add_entities",
            id="inside_if_block",
        ),
        pytest.param(
            """
async def async_setup_entry(hass, entry, async_add_entities):
    @callback
    def _async_add_new_devices(devices):
        async_add_entities([SensorA(device) for device in devices])
        async_add_entities([SensorB(device) for device in devices])
""",
            [6],
            "async_add_entities",
            id="nested_callback",
        ),
        pytest.param(
            """
async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([SensorA()])
    coordinator = entry.runtime_data
    async_add_entities([SensorB(coordinator)])
""",
            [5],
            "async_add_entities",
            id="separated_by_other_statement",
        ),
        pytest.param(
            """
async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([SensorA()])
    if entry.data["extra"]:
        async_add_entities([SensorB()])
""",
            [5],
            "async_add_entities",
            id="inside_if_after_call",
        ),
        pytest.param(
            """
async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([SensorA()])
    if entry.data["extra"]:
        async_add_entities([SensorB()])
    else:
        async_add_entities([SensorC()])
""",
            [5, 7],
            "async_add_entities",
            id="inside_if_and_else_after_call",
        ),
        pytest.param(
            """
async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([SensorA()])
    screensaver = coordinator.data.screensaver
    if screensaver and screensaver.modes:
        async_add_entities([SensorB()])
""",
            [6],
            "async_add_entities",
            id="inside_if_after_other_statement",
        ),
        pytest.param(
            """
async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([SensorA()])
    with suppress(KeyError):
        async_add_entities([SensorB(entry.data["extra"])])
""",
            [5],
            "async_add_entities",
            id="inside_with_after_call",
        ),
        pytest.param(
            """
async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([SensorA()])
    try:
        async_add_entities([SensorB()])
    except ValueError:
        pass
""",
            [5],
            "async_add_entities",
            id="inside_try_after_call",
        ),
        pytest.param(
            """
async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([SensorA()])
    for description in DESCRIPTIONS:
        entities.append(SensorB(description))
    async_add_entities(entities)
""",
            [6],
            "async_add_entities",
            id="separated_by_loop_without_call",
        ),
        pytest.param(
            """
async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([SensorA()])

    async def _async_refresh():
        await coordinator.async_refresh()

    async_add_entities([SensorB()])
""",
            [8],
            "async_add_entities",
            id="separated_by_nested_function",
        ),
        pytest.param(
            """
async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([SensorA()], config_subentry_id=subentry_id)
    coordinator = entry.runtime_data
    if coordinator.data.extra:
        async_add_entities([SensorB()], config_subentry_id=subentry_id)
""",
            [6],
            "async_add_entities",
            id="same_subentry_after_other_statement",
        ),
        pytest.param(
            """
def setup_platform(hass, config, add_entities, discovery_info=None):
    add_entities([SensorA()])
    add_entities([SensorB()])
""",
            [4],
            "add_entities",
            id="setup_platform",
        ),
    ],
)
def test_sequential_flagged(
    linter: UnittestLinter,
    add_entities_checker: SequentialAddEntitiesChecker,
    code: str,
    expected_lines: list[int],
    callback_name: str,
) -> None:
    """Test that sequential async_add_entities calls are flagged."""
    root_node = astroid.parse(code, INTEGRATION_MODULE)
    walk_checker(linter, add_entities_checker, root_node)

    messages = linter.release_messages()
    assert [message.line for message in messages] == expected_lines
    assert {message.msg_id for message in messages} == {
        "home-assistant-sequential-add-entities"
    }
    assert {message.args for message in messages} == {(callback_name,)}
