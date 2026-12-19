"""The tests for AlarmDecoder integration."""

from typing import Any, Self
from unittest.mock import MagicMock

EVENTS = (
    "on_message",
    "on_rfx_message",
    "on_zone_fault",
    "on_zone_restore",
    "on_close",
    "on_expander_message",
)


class Handlers(list):
    """Stand-in for an alarmdecoder event: `+=` adds a handler."""

    def __iadd__(self, handler: Any) -> Self:
        """Add a handler."""
        self.append(handler)
        return self

    def fire(self, sender: Any, **kwargs: Any) -> None:
        """Call every handler the way the library does, with keyword arguments."""
        for handler in list(self):
            handler(sender, **kwargs)


def make_controller() -> MagicMock:
    """Return a controller mock whose events collect their handlers."""
    controller = MagicMock()
    for event in EVENTS:
        setattr(controller, event, Handlers())
    return controller
