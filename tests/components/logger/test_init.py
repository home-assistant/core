"""The tests for the Logger component."""

from collections import defaultdict
import datetime as dt
import logging
from types import ModuleType
from typing import Any
from unittest.mock import Mock, patch

import pytest
from pytest_homeassistant.common import (
    MockUser,
    async_call_logger_set_level,
    async_fire_time_changed,
    import_and_test_deprecated_constant_enum,
)

from homeassistant.components import logger
from homeassistant.components.logger import DOMAIN, LOGSEVERITY
from homeassistant.components.logger.const import LoggerService, LoggerServiceArgument
from homeassistant.components.logger.helpers import SAVE_DELAY_LONG
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import Unauthorized
from homeassistant.helpers import issue_registry as ir
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

HASS_NS = "unused.homeassistant"
COMPONENTS_NS = f"{HASS_NS}.components"
ZONE_NS = f"{COMPONENTS_NS}.zone"
GROUP_NS = f"{COMPONENTS_NS}.group"
CONFIGED_NS = "otherlibx"
UNCONFIG_NS = "unconfigurednamespace"
INTEGRATION = "test_logging"
INTEGRATION_NS = f"homeassistant.components.{INTEGRATION}"


async def test_log_filtering(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test logging filters."""

    assert await async_setup_component(
        hass,
        DOMAIN,
        {
            "logger": {
                "default": "warning",
                "logs": {
                    "test.filter": "info",
                },
                "filters": {
                    "test.filter": [
                        "doesntmatchanything",
                        ".*shouldfilterall.*",
                        "^filterthis:.*",
                        "in the middle",
                    ],
                    "test.other_filter": [".*otherfilterer"],
                },
            }
        },
    )
    await hass.async_block_till_done()

    filter_logger = logging.getLogger("test.filter")

    def msg_test(logger, result, message, *args):
        logger.error(message, *args)
        formatted_message = message % args
        assert (formatted_message in caplog.text) == result
        caplog.clear()

    msg_test(
        filter_logger, False, "this line containing shouldfilterall should be filtered"
    )
    msg_test(filter_logger, True, "this line should not be filtered filterthis:")
    msg_test(filter_logger, False, "this in the middle should be filtered")
    msg_test(filter_logger, False, "filterthis: should be filtered")
    msg_test(filter_logger, False, "format string shouldfilter%s", "all")
    msg_test(filter_logger, True, "format string shouldfilter%s", "not")

    # Filtering should work even if log level is modified
    async with async_call_logger_set_level(
        "test.filter", "WARNING", hass=hass, caplog=caplog
    ):
        assert filter_logger.getEffectiveLevel() == logging.WARNING
        msg_test(
            filter_logger,
            False,
            "this line containing shouldfilterall should still be filtered",
        )

        # Filtering should be scoped to a service
        msg_test(
            filter_logger,
            True,
            "this line containing otherfilterer should not be filtered",
        )
        msg_test(
            logging.getLogger("test.other_filter"),
            False,
            "this line containing otherfilterer SHOULD be filtered",
        )


async def test_log_filtering_list_does_not_filter_children(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test a plain list of patterns only filters the exact logger."""
    assert await async_setup_component(
        hass,
        DOMAIN,
        {DOMAIN: {"filters": {"test.list_filter": ["filterme"]}}},
    )
    await hass.async_block_till_done()

    logging.getLogger("test.list_filter").error("filterme on parent")
    logging.getLogger("test.list_filter.child").error("filterme on child")

    assert "filterme on parent" not in caplog.text
    assert "filterme on child" in caplog.text


async def test_log_filtering_include_children(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test filters can be applied to existing and future child loggers."""
    existing_child = logging.getLogger("test.child_filter.existing")

    assert await async_setup_component(
        hass,
        DOMAIN,
        {
            DOMAIN: {
                "filters": {
                    "test.child_filter": {
                        "patterns": ["filterme"],
                        "include_children": True,
                    },
                    "test.mapping_filter": {"patterns": ["filterme"]},
                },
            }
        },
    )
    await hass.async_block_till_done()

    new_child = logging.getLogger("test.child_filter.new.grandchild")

    for filtered_logger in (
        logging.getLogger("test.child_filter"),
        existing_child,
        new_child,
    ):
        filtered_logger.error("filterme from %s", filtered_logger.name)
        filtered_logger.error("keep from %s", filtered_logger.name)
        assert f"filterme from {filtered_logger.name}" not in caplog.text
        assert f"keep from {filtered_logger.name}" in caplog.text

    # A logger that only shares a name prefix is not a child
    logging.getLogger("test.child_filterother").error("filterme sibling")
    assert "filterme sibling" in caplog.text

    # The mapping form without include_children behaves like a plain list
    logging.getLogger("test.mapping_filter").error("filterme mapping parent")
    logging.getLogger("test.mapping_filter.child").error("filterme mapping child")
    assert "filterme mapping parent" not in caplog.text
    assert "filterme mapping child" in caplog.text


@pytest.mark.parametrize("root_key", ["", "root"])
async def test_log_filtering_root_include_children(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture, root_key: str
) -> None:
    """Test a root filter with include_children filters all loggers."""
    pattern = f"rootfilterme-{root_key or 'empty'}"
    assert await async_setup_component(
        hass,
        DOMAIN,
        {
            DOMAIN: {
                "filters": {
                    root_key: {"patterns": [pattern], "include_children": True},
                },
            }
        },
    )
    await hass.async_block_till_done()

    logging.getLogger("test.root_filter.child").error("%s child", pattern)
    logging.getLogger("test.root_filter.child").error("rootkeep child")
    logging.getLogger().error("%s root", pattern)

    assert pattern not in caplog.text
    assert "rootkeep child" in caplog.text


@pytest.mark.parametrize(
    "filters",
    [
        pytest.param({"test": {"include_children": True}}, id="missing_patterns"),
        pytest.param({"test": {"patterns": ["("]}}, id="invalid_regex"),
        pytest.param(
            {"test": {"patterns": ["x"], "unknown": True}}, id="unknown_option"
        ),
        pytest.param({"test": "not a list"}, id="invalid_type"),
    ],
)
async def test_invalid_filter_config(
    hass: HomeAssistant, filters: dict[str, Any]
) -> None:
    """Test invalid filter configurations are rejected."""
    assert not await async_setup_component(hass, DOMAIN, {DOMAIN: {"filters": filters}})


async def test_setting_level(hass: HomeAssistant) -> None:
    """Test we set log levels."""
    mocks = defaultdict(Mock)

    with patch("logging.getLogger", mocks.__getitem__):
        assert await async_setup_component(
            hass,
            DOMAIN,
            {
                "logger": {
                    "default": "warning",
                    "logs": {
                        "test": "info",
                        "test.child": "debug",
                        "test.child.child": "warning",
                    },
                }
            },
        )
        await hass.async_block_till_done()

    assert len(mocks) == 5

    assert len(mocks[""].orig_setLevel.mock_calls) == 1
    assert mocks[""].orig_setLevel.mock_calls[0][1][0] == LOGSEVERITY["WARNING"]

    assert len(mocks["test"].orig_setLevel.mock_calls) == 1
    assert mocks["test"].orig_setLevel.mock_calls[0][1][0] == LOGSEVERITY["INFO"]

    assert len(mocks["test.child"].orig_setLevel.mock_calls) == 1
    assert mocks["test.child"].orig_setLevel.mock_calls[0][1][0] == LOGSEVERITY["DEBUG"]

    assert len(mocks["test.child.child"].orig_setLevel.mock_calls) == 1
    assert (
        mocks["test.child.child"].orig_setLevel.mock_calls[0][1][0]
        == LOGSEVERITY["WARNING"]
    )

    assert len(mocks["homeassistant.components.logger"].orig_setLevel.mock_calls) == 0

    # Test set default level
    with patch("logging.getLogger", mocks.__getitem__):
        await hass.services.async_call(
            DOMAIN,
            LoggerService.SET_DEFAULT_LEVEL,
            {LoggerServiceArgument.LEVEL: "fatal"},
            blocking=True,
        )
    assert len(mocks[""].orig_setLevel.mock_calls) == 2
    assert mocks[""].orig_setLevel.mock_calls[1][1][0] == LOGSEVERITY["FATAL"]

    # Test update other loggers
    with patch("logging.getLogger", mocks.__getitem__):
        await hass.services.async_call(
            DOMAIN,
            LoggerService.SET_LEVEL,
            {"test.child": "info", "new_logger": "notset"},
            blocking=True,
        )
    assert len(mocks) == 6

    assert len(mocks["test.child"].orig_setLevel.mock_calls) == 2
    assert mocks["test.child"].orig_setLevel.mock_calls[1][1][0] == LOGSEVERITY["INFO"]

    assert len(mocks["new_logger"].orig_setLevel.mock_calls) == 1
    assert (
        mocks["new_logger"].orig_setLevel.mock_calls[0][1][0] == LOGSEVERITY["NOTSET"]
    )


async def test_can_set_level_from_yaml(hass: HomeAssistant) -> None:
    """Test logger propagation."""

    assert await async_setup_component(
        hass,
        DOMAIN,
        {
            "logger": {
                "logs": {
                    CONFIGED_NS: "warning",
                    f"{CONFIGED_NS}.info": "info",
                    f"{CONFIGED_NS}.debug": "debug",
                    HASS_NS: "warning",
                    COMPONENTS_NS: "info",
                    ZONE_NS: "debug",
                    GROUP_NS: "info",
                },
            }
        },
    )
    await _assert_log_levels(hass)
    _reset_logging()


async def test_can_set_level_from_store(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """Test setting up logs from store."""
    hass_storage["core.logger"] = {
        "data": {
            "logs": {
                CONFIGED_NS: {
                    "level": "WARNING",
                    "persistence": "once",
                    "type": "module",
                },
                f"{CONFIGED_NS}.info": {
                    "level": "INFO",
                    "persistence": "once",
                    "type": "module",
                },
                f"{CONFIGED_NS}.debug": {
                    "level": "DEBUG",
                    "persistence": "once",
                    "type": "module",
                },
                HASS_NS: {"level": "WARNING", "persistence": "once", "type": "module"},
                COMPONENTS_NS: {
                    "level": "INFO",
                    "persistence": "once",
                    "type": "module",
                },
                ZONE_NS: {"level": "DEBUG", "persistence": "once", "type": "module"},
                GROUP_NS: {"level": "INFO", "persistence": "once", "type": "module"},
            }
        },
        "key": "core.logger",
        "version": 1,
    }
    assert await async_setup_component(hass, DOMAIN, {})
    await _assert_log_levels(hass)
    _reset_logging()


async def _assert_log_levels(hass: HomeAssistant) -> None:
    assert logging.getLogger(UNCONFIG_NS).level == logging.NOTSET
    assert logging.getLogger(UNCONFIG_NS).isEnabledFor(logging.CRITICAL) is True
    assert (
        logging.getLogger(f"{UNCONFIG_NS}.any").isEnabledFor(logging.CRITICAL) is True
    )
    assert (
        logging.getLogger(f"{UNCONFIG_NS}.any.any").isEnabledFor(logging.CRITICAL)
        is True
    )

    assert logging.getLogger(CONFIGED_NS).isEnabledFor(logging.DEBUG) is False
    assert logging.getLogger(CONFIGED_NS).isEnabledFor(logging.WARNING) is True
    assert logging.getLogger(f"{CONFIGED_NS}.any").isEnabledFor(logging.WARNING) is True
    assert (
        logging.getLogger(f"{CONFIGED_NS}.any.any").isEnabledFor(logging.WARNING)
        is True
    )
    assert logging.getLogger(f"{CONFIGED_NS}.info").isEnabledFor(logging.DEBUG) is False
    assert logging.getLogger(f"{CONFIGED_NS}.info").isEnabledFor(logging.INFO) is True
    assert (
        logging.getLogger(f"{CONFIGED_NS}.info.any").isEnabledFor(logging.DEBUG)
        is False
    )
    assert (
        logging.getLogger(f"{CONFIGED_NS}.info.any").isEnabledFor(logging.INFO) is True
    )
    assert logging.getLogger(f"{CONFIGED_NS}.debug").isEnabledFor(logging.DEBUG) is True
    assert (
        logging.getLogger(f"{CONFIGED_NS}.debug.any").isEnabledFor(logging.DEBUG)
        is True
    )

    assert logging.getLogger(HASS_NS).isEnabledFor(logging.DEBUG) is False
    assert logging.getLogger(HASS_NS).isEnabledFor(logging.WARNING) is True

    assert logging.getLogger(COMPONENTS_NS).isEnabledFor(logging.DEBUG) is False
    assert logging.getLogger(COMPONENTS_NS).isEnabledFor(logging.WARNING) is True
    assert logging.getLogger(COMPONENTS_NS).isEnabledFor(logging.INFO) is True

    assert logging.getLogger(GROUP_NS).isEnabledFor(logging.DEBUG) is False
    assert logging.getLogger(GROUP_NS).isEnabledFor(logging.WARNING) is True
    assert logging.getLogger(GROUP_NS).isEnabledFor(logging.INFO) is True

    assert logging.getLogger(f"{GROUP_NS}.any").isEnabledFor(logging.DEBUG) is False
    assert logging.getLogger(f"{GROUP_NS}.any").isEnabledFor(logging.WARNING) is True
    assert logging.getLogger(f"{GROUP_NS}.any").isEnabledFor(logging.INFO) is True

    assert logging.getLogger(ZONE_NS).isEnabledFor(logging.DEBUG) is True
    assert logging.getLogger(f"{ZONE_NS}.any").isEnabledFor(logging.DEBUG) is True

    await hass.services.async_call(
        logger.DOMAIN,
        LoggerService.SET_LEVEL,
        {f"{UNCONFIG_NS}.any": "debug"},
        blocking=True,
    )

    assert logging.getLogger(UNCONFIG_NS).level == logging.NOTSET
    assert logging.getLogger(f"{UNCONFIG_NS}.any").level == logging.DEBUG
    assert logging.getLogger(UNCONFIG_NS).level == logging.NOTSET

    await hass.services.async_call(
        logger.DOMAIN,
        LoggerService.SET_DEFAULT_LEVEL,
        {LoggerServiceArgument.LEVEL: "debug"},
        blocking=True,
    )

    assert logging.getLogger(UNCONFIG_NS).isEnabledFor(logging.DEBUG) is True
    assert logging.getLogger(f"{UNCONFIG_NS}.any").isEnabledFor(logging.DEBUG) is True
    assert (
        logging.getLogger(f"{UNCONFIG_NS}.any.any").isEnabledFor(logging.DEBUG) is True
    )
    assert logging.getLogger("").isEnabledFor(logging.DEBUG) is True

    assert logging.getLogger(COMPONENTS_NS).isEnabledFor(logging.DEBUG) is False
    assert logging.getLogger(GROUP_NS).isEnabledFor(logging.DEBUG) is False

    logging.getLogger(CONFIGED_NS).setLevel(logging.INFO)
    assert logging.getLogger(CONFIGED_NS).level == logging.WARNING

    logging.getLogger("").setLevel(logging.NOTSET)


def _reset_logging():
    """Reset loggers."""
    logging.getLogger(CONFIGED_NS).orig_setLevel(logging.NOTSET)
    logging.getLogger(f"{CONFIGED_NS}.info").orig_setLevel(logging.NOTSET)
    logging.getLogger(f"{CONFIGED_NS}.debug").orig_setLevel(logging.NOTSET)
    logging.getLogger(HASS_NS).orig_setLevel(logging.NOTSET)
    logging.getLogger(COMPONENTS_NS).orig_setLevel(logging.NOTSET)
    logging.getLogger(ZONE_NS).orig_setLevel(logging.NOTSET)
    logging.getLogger(GROUP_NS).orig_setLevel(logging.NOTSET)
    logging.getLogger(INTEGRATION_NS).orig_setLevel(logging.NOTSET)


async def test_can_set_integration_level_from_store(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """Test setting up integration logs from store."""
    hass_storage["core.logger"] = {
        "data": {
            "logs": {
                INTEGRATION: {
                    "level": "WARNING",
                    "persistence": "once",
                    "type": "integration",
                },
            }
        },
        "key": "core.logger",
        "version": 1,
    }
    assert await async_setup_component(hass, DOMAIN, {})

    assert logging.getLogger(INTEGRATION_NS).isEnabledFor(logging.DEBUG) is False
    assert logging.getLogger(INTEGRATION_NS).isEnabledFor(logging.WARNING) is True

    _reset_logging()


async def test_chattier_log_level_wins_1(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """Test chattier log level in store takes precedence."""
    hass_storage["core.logger"] = {
        "data": {
            "logs": {
                INTEGRATION_NS: {
                    "level": "DEBUG",
                    "persistence": "once",
                    "type": "module",
                },
            }
        },
        "key": "core.logger",
        "version": 1,
    }
    assert await async_setup_component(
        hass,
        DOMAIN,
        {
            "logger": {
                "logs": {
                    INTEGRATION_NS: "warning",
                }
            }
        },
    )

    assert logging.getLogger(INTEGRATION_NS).isEnabledFor(logging.DEBUG) is True
    assert logging.getLogger(INTEGRATION_NS).isEnabledFor(logging.WARNING) is True

    _reset_logging()


async def test_chattier_log_level_wins_2(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """Test chattier log level in yaml takes precedence."""
    hass_storage["core.logger"] = {
        "data": {
            "logs": {
                INTEGRATION_NS: {
                    "level": "WARNING",
                    "persistence": "once",
                    "type": "module",
                },
            }
        },
        "key": "core.logger",
        "version": 1,
    }
    assert await async_setup_component(
        hass, DOMAIN, {"logger": {"logs": {INTEGRATION_NS: "debug"}}}
    )

    assert logging.getLogger(INTEGRATION_NS).isEnabledFor(logging.DEBUG) is True
    assert logging.getLogger(INTEGRATION_NS).isEnabledFor(logging.WARNING) is True

    _reset_logging()


async def test_log_once_removed_from_store(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """Test logs with persistence "once" are removed from the store at startup."""
    store_contents = {
        "data": {
            "logs": {
                ZONE_NS: {"type": "module", "level": "DEBUG", "persistence": "once"}
            }
        },
        "key": "core.logger",
        "version": 1,
    }
    hass_storage["core.logger"] = store_contents

    assert await async_setup_component(hass, DOMAIN, {})

    assert hass_storage["core.logger"]["data"] == store_contents["data"]

    async_fire_time_changed(
        hass, dt_util.utcnow() + dt.timedelta(seconds=SAVE_DELAY_LONG)
    )
    await hass.async_block_till_done()

    assert hass_storage["core.logger"]["data"] == {"logs": {}}


@pytest.mark.parametrize("service", ["set_level", "set_default_level"])
async def test_services_require_admin(
    hass: HomeAssistant, hass_read_only_user: MockUser, service: str
) -> None:
    """Test logger services require admin."""
    assert await async_setup_component(hass, DOMAIN, {})

    with pytest.raises(Unauthorized):
        await hass.services.async_call(
            logger.DOMAIN,
            service,
            {"level": "debug"} if service == "set_default_level" else {"test": "debug"},
            context=Context(user_id=hass_read_only_user.id),
            blocking=True,
        )


@pytest.mark.parametrize(
    ("logger_config", "expected_loggers"),
    [
        pytest.param(
            {"logs": {"httpx": "debug"}},
            "- `httpx` → `httpx2`",
            id="logs",
        ),
        pytest.param(
            {"filters": {"httpcore.http11": ["ignore me"]}},
            "- `httpcore.http11` → `httpcore2.http11`",
            id="filters_submodule",
        ),
        pytest.param(
            {
                "logs": {"httpx": "debug", "httpcore": "info", "other": "info"},
                "filters": {"httpx": ["ignore me"]},
            },
            "- `httpcore` → `httpcore2`\n- `httpx` → `httpx2`",
            id="logs_and_filters",
        ),
    ],
)
async def test_renamed_loggers_issue(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    logger_config: dict[str, Any],
    expected_loggers: str,
) -> None:
    """Test a repair issue is created for renamed httpx logger names."""
    assert await async_setup_component(hass, DOMAIN, {DOMAIN: logger_config})

    issue = issue_registry.async_get_issue(DOMAIN, "renamed_loggers")
    assert issue is not None
    assert issue.severity is ir.IssueSeverity.WARNING
    assert issue.translation_placeholders == {"loggers": expected_loggers}


@pytest.mark.parametrize(
    "logger_config",
    [
        pytest.param({}, id="empty"),
        pytest.param(
            {
                "logs": {"httpx2": "debug", "httpxyz": "info"},
                "filters": {"httpcore2.http11": ["ignore me"]},
            },
            id="new_names",
        ),
    ],
)
async def test_no_renamed_loggers_issue(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    logger_config: dict[str, Any],
) -> None:
    """Test no repair issue is created without renamed logger names."""
    assert await async_setup_component(hass, DOMAIN, {DOMAIN: logger_config})

    assert issue_registry.async_get_issue(DOMAIN, "renamed_loggers") is None


@pytest.mark.parametrize(
    "module",
    [
        pytest.param(logger, id="logger"),
        pytest.param(logger.const, id="logger.const"),
    ],
)
@pytest.mark.parametrize(
    "replacement",
    [pytest.param(LoggerService.SET_LEVEL, id="SERVICE_SET_LEVEL")],
)
def test_deprecated_constants(
    caplog: pytest.LogCaptureFixture,
    module: ModuleType,
    replacement: LoggerService,
) -> None:
    """Test deprecated constants."""
    import_and_test_deprecated_constant_enum(
        caplog, module, replacement, "SERVICE_", "2028.2.0"
    )
