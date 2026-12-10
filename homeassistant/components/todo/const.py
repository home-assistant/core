"""Constants for the To-do integration."""

from enum import IntFlag, StrEnum
from functools import partial
from typing import TYPE_CHECKING, Final

from homeassistant.helpers.deprecation import (
    DeprecatedAlias,
    DeprecatedConstant,
    DeprecatedConstantEnum,
    all_with_deprecated_constants,
    check_if_deprecated_constant,
    dir_with_deprecated_constants,
)
from homeassistant.util.hass_dict import HassKey

if TYPE_CHECKING:
    from homeassistant.helpers.entity_component import EntityComponent

    from .entity import TodoListEntity

DOMAIN: Final = "todo"
DATA_COMPONENT: HassKey[EntityComponent[TodoListEntity]] = HassKey(DOMAIN)


class TodoService(StrEnum):
    """Services for the To-do integration."""

    ADD_ITEM = "add_item"
    UPDATE_ITEM = "update_item"
    REMOVE_ITEM = "remove_item"
    GET_ITEMS = "get_items"
    REMOVE_COMPLETED_ITEMS = "remove_completed_items"


class TodoListEntityFeature(IntFlag):
    """Supported features of the To-do List entity."""

    CREATE_TODO_ITEM = 1
    DELETE_TODO_ITEM = 2
    UPDATE_TODO_ITEM = 4
    MOVE_TODO_ITEM = 8
    SET_DUE_DATE_ON_ITEM = 16
    SET_DUE_DATETIME_ON_ITEM = 32
    SET_DESCRIPTION_ON_ITEM = 64


class TodoItemStatus(StrEnum):
    """Status or confirmation of a To-do List Item.

    This is a subset of the statuses supported in rfc5545.
    """

    NEEDS_ACTION = "needs_action"
    COMPLETED = "completed"


class TodoServiceArgument(StrEnum):
    """Store keys for todo service arguments."""

    DESCRIPTION = "description"
    DUE_DATE = "due_date"
    DUE_DATETIME = "due_datetime"
    ITEM = "item"
    RENAME = "rename"
    STATUS = "status"


_DEPRECATED_TodoServices = DeprecatedAlias(
    TodoService, "homeassistant.components.todo.TodoService", "2028.2.0"
)

_DEPRECATED_ATTR_DUE = DeprecatedConstant("due", '"due"', "2028.2.0")
_DEPRECATED_ATTR_DESCRIPTION = DeprecatedConstantEnum(
    TodoServiceArgument.DESCRIPTION, "2028.2.0"
)
_DEPRECATED_ATTR_DUE_DATE = DeprecatedConstantEnum(
    TodoServiceArgument.DUE_DATE, "2028.2.0"
)
_DEPRECATED_ATTR_DUE_DATETIME = DeprecatedConstantEnum(
    TodoServiceArgument.DUE_DATETIME, "2028.2.0"
)
_DEPRECATED_ATTR_ITEM = DeprecatedConstantEnum(TodoServiceArgument.ITEM, "2028.2.0")
_DEPRECATED_ATTR_RENAME = DeprecatedConstantEnum(TodoServiceArgument.RENAME, "2028.2.0")
_DEPRECATED_ATTR_STATUS = DeprecatedConstantEnum(TodoServiceArgument.STATUS, "2028.2.0")

__getattr__ = partial(check_if_deprecated_constant, module_globals=globals())
__dir__ = partial(
    dir_with_deprecated_constants, module_globals_keys=[*globals().keys()]
)
__all__ = all_with_deprecated_constants(globals())
