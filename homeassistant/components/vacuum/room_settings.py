"""Types for settings attached to vacuum segments."""

from typing import NotRequired, TypedDict

type RoomSettingValue = str | int


class RoomSettingOption(TypedDict):
    """A selectable value and its provider-supplied display label."""

    value: RoomSettingValue
    label: str


class RoomSetting(TypedDict):
    """Current value and accepted input for a room setting.

    Options define the complete set of accepted values and do not use bounds.
    Without options, writable settings accept integers, with optional bounds.
    String values require options. Integers must be JSON safe.
    """

    value: RoomSettingValue | None
    writable: bool
    options: NotRequired[list[RoomSettingOption]]
    minimum: NotRequired[int]
    maximum: NotRequired[int]
    unit: NotRequired[str]


class RoomSettings(TypedDict):
    """Settings for one segment with an opaque optimistic write revision.

    Use mode, suction, route, passes, water and scrub for common controls.
    The frontend localizes these keys and displays other keys as provided.
    """

    name: str
    revision: str
    settings: dict[str, RoomSetting]
