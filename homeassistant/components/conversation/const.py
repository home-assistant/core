"""Const for conversation integration."""

from enum import IntFlag, StrEnum
from functools import partial
from typing import TYPE_CHECKING, Final

from homeassistant.helpers.deprecation import (
    DeprecatedConstantEnum,
    all_with_deprecated_constants,
    check_if_deprecated_constant,
    dir_with_deprecated_constants,
)
from homeassistant.util.hass_dict import HassKey

if TYPE_CHECKING:
    from homeassistant.helpers.entity_component import EntityComponent

    from .entity import ConversationEntity

DOMAIN: Final = "conversation"
HOME_ASSISTANT_AGENT = "conversation.home_assistant"

DATA_COMPONENT: HassKey[EntityComponent[ConversationEntity]] = HassKey(DOMAIN)


class ConversationEntityFeature(IntFlag):
    """Supported features of the conversation entity."""

    CONTROL = 1
    AUDIO_INPUT = 2
    AUDIO_OUTPUT = 4


METADATA_CUSTOM_SENTENCE = "hass_custom_sentence"
METADATA_CUSTOM_FILE = "hass_custom_file"


class IntentSource(StrEnum):
    """Source of intents."""

    CONFIG = "config"
    TRIGGER = "trigger"


class ChatLogEventType(StrEnum):
    """Chat log event type."""

    INITIAL_STATE = "initial_state"
    CREATED = "created"
    UPDATED = "updated"
    DELETED = "deleted"
    CONTENT_ADDED = "content_added"


class ConversationService(StrEnum):
    """Store keys for conversation services."""

    PROCESS = "process"
    RELOAD = "reload"


class ConversationServiceArgument(StrEnum):
    """Store keys for conversation service arguments."""

    AGENT_ID = "agent_id"
    CONVERSATION_ID = "conversation_id"
    LANGUAGE = "language"
    TEXT = "text"


_DEPRECATED_ATTR_AGENT_ID = DeprecatedConstantEnum(
    ConversationServiceArgument.AGENT_ID, "2028.2.0"
)
_DEPRECATED_ATTR_CONVERSATION_ID = DeprecatedConstantEnum(
    ConversationServiceArgument.CONVERSATION_ID, "2028.2.0"
)
_DEPRECATED_ATTR_LANGUAGE = DeprecatedConstantEnum(
    ConversationServiceArgument.LANGUAGE, "2028.2.0"
)
_DEPRECATED_ATTR_TEXT = DeprecatedConstantEnum(
    ConversationServiceArgument.TEXT, "2028.2.0"
)
_DEPRECATED_SERVICE_PROCESS = DeprecatedConstantEnum(
    ConversationService.PROCESS, "2028.2.0"
)

__getattr__ = partial(check_if_deprecated_constant, module_globals=globals())
__dir__ = partial(
    dir_with_deprecated_constants, module_globals_keys=[*globals().keys()]
)
__all__ = all_with_deprecated_constants(globals())
