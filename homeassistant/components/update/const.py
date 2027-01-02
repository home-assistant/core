"""Constants for the update component."""

from enum import IntFlag, StrEnum
from functools import partial
from typing import TYPE_CHECKING, Final

import probatio

from homeassistant.helpers.deprecation import (
    DeprecatedConstantEnum,
    all_with_deprecated_constants,
    check_if_deprecated_constant,
    dir_with_deprecated_constants,
)
from homeassistant.util.hass_dict import HassKey

if TYPE_CHECKING:
    from homeassistant.helpers.entity_component import EntityComponent

    from .entity import UpdateEntity

DOMAIN: Final = "update"
DATA_COMPONENT: HassKey[EntityComponent[UpdateEntity]] = HassKey(DOMAIN)


class UpdateEntityStateAttribute(StrEnum):
    """State attributes for update entities."""

    AUTO_UPDATE = "auto_update"
    DISPLAY_PRECISION = "display_precision"
    INSTALLED_VERSION = "installed_version"
    INSTALL_PHASE = "install_phase"
    IN_PROGRESS = "in_progress"
    LATEST_VERSION = "latest_version"
    MANUAL_ACTION = "manual_action"
    RELEASE_SUMMARY = "release_summary"
    RELEASE_URL = "release_url"
    SKIPPED_VERSION = "skipped_version"
    TITLE = "title"
    UPDATE_PERCENTAGE = "update_percentage"


class UpdateEntityFeature(IntFlag):
    """Supported features of the update entity."""

    INSTALL = 1
    SPECIFIC_VERSION = 2
    PROGRESS = 4
    BACKUP = 8
    RELEASE_NOTES = 16


class UpdateDeviceClass(StrEnum):
    """Device class for update."""

    FIRMWARE = "firmware"


class UpdateInstallPhase(StrEnum):
    """Phase of a running update install."""

    PREPARING = "preparing"
    BACKING_UP = "backing_up"
    WAITING = "waiting"
    WAITING_FOR_USER = "waiting_for_user"
    DOWNLOADING = "downloading"
    INSTALLING = "installing"
    RESTARTING = "restarting"
    FINISHING = "finishing"


class UpdateReleaseNotesMessageSeverity(StrEnum):
    """Severity for an update release notes message."""

    INFO = "info"
    WARNING = "warning"
    ERROR = "error"


DEVICE_CLASSES_SCHEMA = probatio.All(probatio.Lower, probatio.Coerce(UpdateDeviceClass))


class UpdateService(StrEnum):
    """Store keys for update services."""

    CLEAR_SKIPPED = "clear_skipped"
    INSTALL = "install"
    SKIP = "skip"


class UpdateServiceArgument(StrEnum):
    """Store keys for update service arguments."""

    BACKUP = "backup"
    VERSION = "version"


_DEPRECATED_ATTR_AUTO_UPDATE = DeprecatedConstantEnum(
    UpdateEntityStateAttribute.AUTO_UPDATE, "2028.2.0"
)
_DEPRECATED_ATTR_BACKUP = DeprecatedConstantEnum(
    UpdateServiceArgument.BACKUP, "2028.2.0"
)
_DEPRECATED_ATTR_DISPLAY_PRECISION = DeprecatedConstantEnum(
    UpdateEntityStateAttribute.DISPLAY_PRECISION, "2028.2.0"
)
_DEPRECATED_ATTR_INSTALLED_VERSION = DeprecatedConstantEnum(
    UpdateEntityStateAttribute.INSTALLED_VERSION, "2028.2.0"
)
_DEPRECATED_ATTR_IN_PROGRESS = DeprecatedConstantEnum(
    UpdateEntityStateAttribute.IN_PROGRESS, "2028.2.0"
)
_DEPRECATED_ATTR_LATEST_VERSION = DeprecatedConstantEnum(
    UpdateEntityStateAttribute.LATEST_VERSION, "2028.2.0"
)
_DEPRECATED_ATTR_RELEASE_SUMMARY = DeprecatedConstantEnum(
    UpdateEntityStateAttribute.RELEASE_SUMMARY, "2028.2.0"
)
_DEPRECATED_ATTR_RELEASE_URL = DeprecatedConstantEnum(
    UpdateEntityStateAttribute.RELEASE_URL, "2028.2.0"
)
_DEPRECATED_ATTR_SKIPPED_VERSION = DeprecatedConstantEnum(
    UpdateEntityStateAttribute.SKIPPED_VERSION, "2028.2.0"
)
_DEPRECATED_ATTR_TITLE = DeprecatedConstantEnum(
    UpdateEntityStateAttribute.TITLE, "2028.2.0"
)
_DEPRECATED_ATTR_UPDATE_PERCENTAGE = DeprecatedConstantEnum(
    UpdateEntityStateAttribute.UPDATE_PERCENTAGE, "2028.2.0"
)
_DEPRECATED_ATTR_VERSION = DeprecatedConstantEnum(
    UpdateServiceArgument.VERSION, "2028.2.0"
)
_DEPRECATED_SERVICE_INSTALL = DeprecatedConstantEnum(UpdateService.INSTALL, "2028.2.0")
_DEPRECATED_SERVICE_SKIP = DeprecatedConstantEnum(UpdateService.SKIP, "2028.2.0")

__getattr__ = partial(check_if_deprecated_constant, module_globals=globals())
__dir__ = partial(
    dir_with_deprecated_constants, module_globals_keys=[*globals().keys()]
)
__all__ = all_with_deprecated_constants(globals())
