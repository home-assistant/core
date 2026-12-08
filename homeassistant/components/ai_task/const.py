"""Constants for the AI Task integration."""

from enum import IntFlag, StrEnum
from functools import partial
import logging
from typing import TYPE_CHECKING, Final

from homeassistant.helpers.deprecation import (
    DeprecatedConstantEnum,
    all_with_deprecated_constants,
    check_if_deprecated_constant,
    dir_with_deprecated_constants,
)
from homeassistant.util.hass_dict import HassKey

if TYPE_CHECKING:
    from homeassistant.components.media_source import local_source
    from homeassistant.helpers.entity_component import EntityComponent

    from . import AITaskPreferences
    from .entity import AITaskEntity

DOMAIN: Final = "ai_task"
LOGGER: Final = logging.getLogger(__package__)
DATA_COMPONENT: HassKey[EntityComponent[AITaskEntity]] = HassKey(DOMAIN)
DATA_PREFERENCES: HassKey[AITaskPreferences] = HassKey(f"{DOMAIN}_preferences")
DATA_MEDIA_SOURCE: HassKey[local_source.LocalSource] = HassKey(f"{DOMAIN}_media_source")

IMAGE_DIR: Final = "image"
IMAGE_EXPIRY_TIME = 60 * 60  # 1 hour

ATTR_REQUIRED: Final = "required"

DEFAULT_SYSTEM_PROMPT = (
    "You are a Home Assistant expert and help users with their tasks."
)


class AITaskEntityFeature(IntFlag):
    """Supported features of the AI task entity."""

    GENERATE_DATA = 1
    """Generate data based on instructions."""

    SUPPORT_ATTACHMENTS = 2
    """Support attachments for all supported tasks."""

    GENERATE_IMAGE = 4
    """Generate images based on instructions."""

    EVALUATE = 8
    """Evaluate typed questions."""


class AITaskService(StrEnum):
    """Store keys for ai task services."""

    CLEAR_IMAGES = "clear_images"
    EVALUATE = "evaluate"
    GENERATE_DATA = "generate_data"
    GENERATE_IMAGE = "generate_image"


class AITaskServiceArgument(StrEnum):
    """Store keys for ai task service arguments."""

    ATTACHMENTS = "attachments"
    DAYS = "days"
    ENTITY_ID = "entity_id"
    INSTRUCTIONS = "instructions"
    QUESTIONS = "questions"
    STATE = "state"
    STRUCTURE = "structure"
    TASK_NAME = "task_name"


_DEPRECATED_SERVICE_CLEAR_IMAGES = DeprecatedConstantEnum(
    AITaskService.CLEAR_IMAGES, "2028.2.0"
)
_DEPRECATED_SERVICE_EVALUATE = DeprecatedConstantEnum(
    AITaskService.EVALUATE, "2028.2.0"
)
_DEPRECATED_SERVICE_GENERATE_DATA = DeprecatedConstantEnum(
    AITaskService.GENERATE_DATA, "2028.2.0"
)
_DEPRECATED_SERVICE_GENERATE_IMAGE = DeprecatedConstantEnum(
    AITaskService.GENERATE_IMAGE, "2028.2.0"
)
_DEPRECATED_ATTR_ATTACHMENTS = DeprecatedConstantEnum(
    AITaskServiceArgument.ATTACHMENTS, "2028.2.0"
)
_DEPRECATED_ATTR_DAYS = DeprecatedConstantEnum(AITaskServiceArgument.DAYS, "2028.2.0")
_DEPRECATED_ATTR_INSTRUCTIONS = DeprecatedConstantEnum(
    AITaskServiceArgument.INSTRUCTIONS, "2028.2.0"
)
_DEPRECATED_ATTR_QUESTIONS = DeprecatedConstantEnum(
    AITaskServiceArgument.QUESTIONS, "2028.2.0"
)
_DEPRECATED_ATTR_STRUCTURE = DeprecatedConstantEnum(
    AITaskServiceArgument.STRUCTURE, "2028.2.0"
)
_DEPRECATED_ATTR_TASK_NAME = DeprecatedConstantEnum(
    AITaskServiceArgument.TASK_NAME, "2028.2.0"
)

__getattr__ = partial(check_if_deprecated_constant, module_globals=globals())
__dir__ = partial(
    dir_with_deprecated_constants, module_globals_keys=[*globals().keys()]
)
__all__ = all_with_deprecated_constants(globals())
