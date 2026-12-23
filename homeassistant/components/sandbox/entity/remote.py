"""Sandbox proxy for ``remote`` entities."""

from collections.abc import Iterable
from typing import Any, override

from homeassistant.components.remote import (
    RemoteEntity,
    RemoteEntityFeature,
    RemoteEntityStateAttribute,
)
from homeassistant.const import STATE_ON

from . import SandboxProxyEntity


# pylint: disable-next=home-assistant-enforce-class-module
class SandboxRemoteEntity(SandboxProxyEntity, RemoteEntity):
    """Proxy for a ``remote`` entity in a sandbox."""

    _features_flag = RemoteEntityFeature

    @property
    @override
    def is_on(self) -> bool | None:
        """Return whether the cached state is ``on``."""
        state = self._state_cache.get("state")
        if state is None:
            return None
        return state == STATE_ON

    @property
    @override
    def current_activity(self) -> str | None:
        """Return the cached current activity."""
        return self._state_cache.get(RemoteEntityStateAttribute.CURRENT_ACTIVITY)

    @property
    @override
    def activity_list(self) -> list[str] | None:
        """Return the configured activity list."""
        value = self.description.capabilities.get(
            RemoteEntityStateAttribute.ACTIVITY_LIST
        )
        return list(value) if value else None

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Forward turn_on."""
        await self._call_service("turn_on", **kwargs)

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Forward turn_off."""
        await self._call_service("turn_off", **kwargs)

    @override
    async def async_toggle(self, **kwargs: Any) -> None:
        """Forward toggle."""
        await self._call_service("toggle", **kwargs)

    @override
    async def async_send_command(self, command: Iterable[str], **kwargs: Any) -> None:
        """Forward send_command."""
        await self._call_service("send_command", command=list(command), **kwargs)

    @override
    async def async_learn_command(self, **kwargs: Any) -> None:
        """Forward learn_command."""
        await self._call_service("learn_command", **kwargs)

    @override
    async def async_delete_command(self, **kwargs: Any) -> None:
        """Forward delete_command."""
        await self._call_service("delete_command", **kwargs)
