"""Syslog notification service."""

import syslog
from typing import Any, override

import probatio

from homeassistant.components.notify import (
    ATTR_TITLE_DEFAULT,
    PLATFORM_SCHEMA as NOTIFY_PLATFORM_SCHEMA,
    BaseNotificationService,
    NotifyServiceArgument,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.typing import ConfigType, DiscoveryInfoType

CONF_FACILITY = "facility"
CONF_OPTION = "option"
CONF_PRIORITY = "priority"

SYSLOG_FACILITY = {
    "kernel": "LOG_KERN",
    "user": "LOG_USER",
    "mail": "LOG_MAIL",
    "daemon": "LOG_DAEMON",
    "auth": "LOG_AUTH",
    "LPR": "LOG_LPR",
    "news": "LOG_NEWS",
    "uucp": "LOG_UUCP",
    "cron": "LOG_CRON",
    "syslog": "LOG_SYSLOG",
    "local0": "LOG_LOCAL0",
    "local1": "LOG_LOCAL1",
    "local2": "LOG_LOCAL2",
    "local3": "LOG_LOCAL3",
    "local4": "LOG_LOCAL4",
    "local5": "LOG_LOCAL5",
    "local6": "LOG_LOCAL6",
    "local7": "LOG_LOCAL7",
}

SYSLOG_OPTION = {
    "pid": "LOG_PID",
    "cons": "LOG_CONS",
    "ndelay": "LOG_NDELAY",
    "nowait": "LOG_NOWAIT",
    "perror": "LOG_PERROR",
}

SYSLOG_PRIORITY = {
    5: "LOG_EMERG",
    4: "LOG_ALERT",
    3: "LOG_CRIT",
    2: "LOG_ERR",
    1: "LOG_WARNING",
    0: "LOG_NOTICE",
    -1: "LOG_INFO",
    -2: "LOG_DEBUG",
}

PLATFORM_SCHEMA = NOTIFY_PLATFORM_SCHEMA.extend(
    {
        probatio.Optional(CONF_FACILITY, default="syslog"): probatio.In(
            SYSLOG_FACILITY.keys()
        ),
        probatio.Optional(CONF_OPTION, default="pid"): probatio.In(
            SYSLOG_OPTION.keys()
        ),
        probatio.Optional(CONF_PRIORITY, default=-1): probatio.In(
            SYSLOG_PRIORITY.keys()
        ),
    }
)


def get_service(
    hass: HomeAssistant,
    config: ConfigType,
    discovery_info: DiscoveryInfoType | None = None,
) -> SyslogNotificationService:
    """Get the syslog notification service."""

    facility = getattr(syslog, SYSLOG_FACILITY[config[CONF_FACILITY]])
    option = getattr(syslog, SYSLOG_OPTION[config[CONF_OPTION]])
    priority = getattr(syslog, SYSLOG_PRIORITY[config[CONF_PRIORITY]])

    return SyslogNotificationService(facility, option, priority)


class SyslogNotificationService(BaseNotificationService):
    """Implement the syslog notification service."""

    def __init__(self, facility, option, priority) -> None:
        """Initialize the service."""
        self._facility = facility
        self._option = option
        self._priority = priority

    @override
    def send_message(self, message: str = "", **kwargs: Any) -> None:
        """Send a message to syslog."""

        title = kwargs.get(NotifyServiceArgument.TITLE, ATTR_TITLE_DEFAULT)

        syslog.openlog(title, self._option, self._facility)
        syslog.syslog(self._priority, message)
        syslog.closelog()
