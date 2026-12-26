"""Provide common notify constants."""

from enum import IntFlag, StrEnum
from functools import partial
import logging
from typing import TYPE_CHECKING, Final

import probatio

from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.deprecation import (
    DeprecatedConstantEnum,
    all_with_deprecated_constants,
    check_if_deprecated_constant,
    dir_with_deprecated_constants,
)
from homeassistant.helpers.entity_component import EntityComponent
from homeassistant.util.hass_dict import HassKey

if TYPE_CHECKING:
    from .entity import NotifyEntity

DOMAIN: Final = "notify"

DATA_COMPONENT: HassKey[EntityComponent[NotifyEntity]] = HassKey(DOMAIN)

# Recipients for a notification
ATTR_RECIPIENTS = "recipients"


LOGGER = logging.getLogger(__package__)


class NotifyEntityFeature(IntFlag):
    """Supported features of a notify entity."""

    TITLE = 1
    ATTACHMENTS = 2


class NotifyService(StrEnum):
    """Store keys for notify services."""

    NOTIFY = "notify"
    PERSISTENT_NOTIFICATION = "persistent_notification"
    SEND_MESSAGE = "send_message"


class NotifyServiceArgument(StrEnum):
    """Store keys for notify service arguments."""

    ATTACHMENTS = "attachments"
    DATA = "data"
    MESSAGE = "message"
    TARGET = "target"
    TITLE = "title"


NOTIFY_SERVICE_SCHEMA = probatio.Schema(
    {
        probatio.Required(NotifyServiceArgument.MESSAGE): cv.string,
        probatio.Optional(NotifyServiceArgument.TITLE): cv.string,
        probatio.Optional(NotifyServiceArgument.TARGET): probatio.All(
            probatio.EnsureList(), [cv.string]
        ),
        probatio.Optional(NotifyServiceArgument.DATA): dict,
    }
)

_DEPRECATED_ATTR_DATA = DeprecatedConstantEnum(NotifyServiceArgument.DATA, "2028.2.0")
_DEPRECATED_ATTR_MESSAGE = DeprecatedConstantEnum(
    NotifyServiceArgument.MESSAGE, "2028.2.0"
)
_DEPRECATED_ATTR_TARGET = DeprecatedConstantEnum(
    NotifyServiceArgument.TARGET, "2028.2.0"
)
_DEPRECATED_ATTR_TITLE = DeprecatedConstantEnum(NotifyServiceArgument.TITLE, "2028.2.0")
_DEPRECATED_SERVICE_NOTIFY = DeprecatedConstantEnum(NotifyService.NOTIFY, "2028.2.0")
_DEPRECATED_SERVICE_PERSISTENT_NOTIFICATION = DeprecatedConstantEnum(
    NotifyService.PERSISTENT_NOTIFICATION, "2028.2.0"
)
_DEPRECATED_SERVICE_SEND_MESSAGE = DeprecatedConstantEnum(
    NotifyService.SEND_MESSAGE, "2028.2.0"
)

__getattr__ = partial(check_if_deprecated_constant, module_globals=globals())
__dir__ = partial(
    dir_with_deprecated_constants, module_globals_keys=[*globals().keys()]
)
__all__ = all_with_deprecated_constants(globals())
