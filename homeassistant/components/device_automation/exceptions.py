"""Device automation exceptions."""

from typing import Any, override

import probatio
from probatio.error import render_path

from homeassistant.exceptions import HomeAssistantError


class InvalidDeviceAutomationConfig(HomeAssistantError, probatio.Invalid):
    """When device automation config is invalid.

    It is a probatio.Invalid, so it is handled like any other config
    validation error, and a HomeAssistantError, so it can be translated.
    """

    def __init__(
        self,
        message: str | None = None,
        *,
        path: list[Any] | None = None,
        translation_domain: str | None = None,
        translation_key: str | None = None,
        translation_placeholders: dict[str, str] | None = None,
    ) -> None:
        """Initialize exception."""
        super().__init__(
            *(() if message is None else (message,)),
            translation_domain=translation_domain,
            translation_key=translation_key,
            translation_placeholders=translation_placeholders,
        )
        if path:
            self.prepend(path)

    @property
    @override
    def msg(self) -> str:
        """Return the message, without the path."""
        if self.generate_message:
            # The translated message, not the translation key in args
            return HomeAssistantError.__str__(self)
        return super().msg

    @property
    @override
    def error_message(self) -> str:
        """Return the message, without the path."""
        return self.msg

    @override
    def __str__(self) -> str:
        """Return the message, with the path."""
        # HomeAssistantError.__str__ caches its result, which would hide a
        # path prepended later
        if not self.path:
            return self.msg
        return f"{self.msg} at '{render_path(self.path)}'"


class DeviceNotFound(HomeAssistantError):
    """When referenced device not found."""


class EntityNotFound(HomeAssistantError):
    """When referenced entity not found."""
