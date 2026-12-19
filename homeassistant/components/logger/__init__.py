"""Support for setting the level of logging for components."""

from collections.abc import Callable, Mapping
from functools import partial
import logging
import re
from typing import Any, override

import probatio

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import config_validation as cv, issue_registry as ir
from homeassistant.helpers.deprecation import (
    check_if_deprecated_constant,
    dir_with_deprecated_constants,
)
from homeassistant.helpers.typing import ConfigType

from . import websocket_api
from .const import (
    _DEPRECATED_SERVICE_SET_LEVEL as _DEPRECATED_SERVICE_SET_LEVEL,
    DOMAIN,
    LOGGER_DEFAULT,
    LOGGER_FILTER_INCLUDE_CHILDREN,
    LOGGER_FILTER_PATTERNS,
    LOGGER_FILTERS,
    LOGGER_LOGS,
    LOGSEVERITY,
    LoggerService,
)
from .helpers import (
    DATA_LOGGER,
    VALID_LOG_LEVEL,
    LoggerDomainConfig,
    LoggerSettings,
    set_default_log_level,
    set_log_levels,
)
from .services import async_setup_services

type LogFilter = Callable[[logging.LogRecord], bool]

FILTER_SCHEMA = probatio.Any(
    probatio.All(
        [cv.is_regex],
        lambda patterns: {
            LOGGER_FILTER_PATTERNS: patterns,
            LOGGER_FILTER_INCLUDE_CHILDREN: False,
        },
    ),
    probatio.Schema(
        {
            probatio.Required(LOGGER_FILTER_PATTERNS): [cv.is_regex],
            probatio.Optional(
                LOGGER_FILTER_INCLUDE_CHILDREN, default=False
            ): cv.boolean,
        }
    ),
)

# Home Assistant moved from httpx to httpx2, which logs under new logger names.
RENAMED_LOGGERS = {"httpx": "httpx2", "httpcore": "httpcore2"}

CONFIG_SCHEMA = probatio.Schema(
    {
        DOMAIN: probatio.Schema(
            {
                probatio.Optional(LOGGER_DEFAULT): VALID_LOG_LEVEL,
                probatio.Optional(LOGGER_LOGS): probatio.Schema(
                    {cv.string: VALID_LOG_LEVEL}
                ),
                probatio.Optional(LOGGER_FILTERS): probatio.Schema(
                    {cv.string: FILTER_SCHEMA}
                ),
            }
        )
    },
    extra=probatio.ALLOW_EXTRA,
)

__all__ = [
    "DOMAIN",
    "LOGSEVERITY",
    "SERVICE_SET_LEVEL",
    "LoggerService",
]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the logger component."""

    settings = LoggerSettings(hass, config)
    logger_config = config.get(DOMAIN, {})
    log_filter_config: dict[str, dict[str, Any]] = logger_config.get(LOGGER_FILTERS, {})

    # Create all filters before the logger class is installed, so loggers on
    # other threads never see child_filters change while they read it
    log_filters = {
        key: _create_log_filter(value[LOGGER_FILTER_PATTERNS])
        for key, value in log_filter_config.items()
    }
    child_filters = {
        key: log_filters[key]
        for key, value in log_filter_config.items()
        if value[LOGGER_FILTER_INCLUDE_CHILDREN]
    }

    domain_config = hass.data[DATA_LOGGER] = LoggerDomainConfig({}, settings)
    logger_class = _get_logger_class(domain_config.overrides, child_filters)
    logging.setLoggerClass(logger_class)
    # Wait for in-flight old-class logger creations so the scan below sees them
    logging.getLogger(__name__)

    for key, log_filter in log_filters.items():
        logging.getLogger(key).addFilter(log_filter)
    for key, log_filter in child_filters.items():
        _add_filter_to_existing_children(logger_class, key, log_filter)

    websocket_api.async_load_websocket_api(hass)

    await settings.async_load()

    # Set default log severity
    _async_check_renamed_loggers(hass, logger_config)

    if LOGGER_DEFAULT in logger_config:
        set_default_log_level(hass, logger_config[LOGGER_DEFAULT])

    # Combine log levels configured in configuration.yaml
    # with log levels set by frontend
    combined_logs = await settings.async_get_levels(hass)
    set_log_levels(hass, combined_logs)

    async_setup_services(hass)

    return True


def _renamed_logger(name: str) -> str | None:
    """Return the new name of a renamed logger, or None if not renamed."""
    for old, new in RENAMED_LOGGERS.items():
        if name == old or name.startswith(f"{old}."):
            return f"{new}{name.removeprefix(old)}"
    return None


@callback
def _async_check_renamed_loggers(
    hass: HomeAssistant, logger_config: ConfigType
) -> None:
    """Create a repair issue if the config uses renamed logger names."""
    renames = {
        name: new_name
        for section in (LOGGER_LOGS, LOGGER_FILTERS)
        for name in logger_config.get(section, {})
        if (new_name := _renamed_logger(name))
    }
    if not renames:
        return
    ir.async_create_issue(
        hass,
        DOMAIN,
        "renamed_loggers",
        is_fixable=False,
        is_persistent=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key="renamed_loggers",
        translation_placeholders={
            "loggers": "\n".join(
                f"- `{old}` → `{new}`" for old, new in sorted(renames.items())
            )
        },
    )


def _create_log_filter(patterns: list[re.Pattern]) -> LogFilter:
    """Create a filter that drops records whose message matches a pattern."""

    def filter_func(logrecord: logging.LogRecord) -> bool:
        return not any(p.search(logrecord.getMessage()) for p in patterns)

    return filter_func


def _is_child_logger(name: str, parent: str) -> bool:
    """Return True if name is a descendant of the parent logger."""
    # Every logger is a descendant of the root logger ("" and "root")
    return parent in ("", logging.root.name) or name.startswith(f"{parent}.")


def _add_filter_to_existing_children(
    logger_class: type[logging.Logger], key: str, log_filter: LogFilter
) -> None:
    """Add a filter to child loggers created before the logger class was set.

    Loggers of logger_class look up child filters themselves when filtering.
    """
    for name, existing in list(logging.root.manager.loggerDict.items()):
        if (
            isinstance(existing, logging.Logger)
            and not isinstance(existing, logger_class)
            and _is_child_logger(name, key)
        ):
            existing.addFilter(log_filter)


def _get_logger_class(
    hass_overrides: dict[str, int], child_filters: Mapping[str, LogFilter]
) -> type[logging.Logger]:
    """Create a logger subclass.

    logging.setLoggerClass checks if it is a subclass of Logger and
    so we cannot use partial to inject hass_overrides.
    """

    class HassLogger(logging.Logger):
        """Home Assistant aware logger class."""

        @override
        def filter(self, record: logging.LogRecord) -> bool | logging.LogRecord:
            """Apply child filters of parent loggers, then own filters."""
            for key, log_filter in child_filters.items():
                if _is_child_logger(self.name, key) and not log_filter(record):
                    return False
            return super().filter(record)

        @override
        def setLevel(self, level: int | str) -> None:
            """Set the log level unless overridden."""
            if self.name in hass_overrides:
                return

            super().setLevel(level)

        def orig_setLevel(self, level: int | str) -> None:
            """Set the log level."""
            super().setLevel(level)

    return HassLogger


__getattr__ = partial(check_if_deprecated_constant, module_globals=globals())
__dir__ = partial(
    dir_with_deprecated_constants, module_globals_keys=[*globals().keys()]
)
