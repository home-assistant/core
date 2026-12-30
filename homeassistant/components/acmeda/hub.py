"""Code to handle a Pulse Hub."""

import asyncio
from collections.abc import Callable
from typing import TYPE_CHECKING

import aiopulse

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.dispatcher import async_dispatcher_send

from .const import ACMEDA_HUB_UPDATE, LOGGER
from .helpers import update_devices

type AcmedaConfigEntry = ConfigEntry[PulseHub]


class PulseHub:
    """Manages a single Pulse Hub."""

    api: aiopulse.Hub | None = None

    def __init__(self, hass: HomeAssistant, config_entry: AcmedaConfigEntry) -> None:
        """Initialize the system."""
        self.config_entry = config_entry
        self.hass = hass
        self.tasks: list[asyncio.Task[None]] = []
        self.cleanup_callbacks: list[Callable[[], None]] = []

    @property
    def title(self) -> str:
        """Return the title of the hub shown in the integrations list."""
        if TYPE_CHECKING:
            assert self.api is not None
        return f"{self.api.id} ({self.api.host})"

    @property
    def host(self) -> str:
        """Return the host of this hub."""
        return self.config_entry.data["host"]  # type: ignore[no-any-return]

    async def async_setup(self, tries: int = 0) -> None:
        """Set up a hub based on host parameter."""
        self.api = hub = aiopulse.Hub(self.host)

        hub.callback_subscribe(self.async_notify_update)  # type: ignore[arg-type]
        self.tasks.append(asyncio.create_task(hub.run()))

        LOGGER.debug("Hub setup complete")

    async def async_reset(self) -> bool:
        """Reset this hub to default state."""

        for cleanup_callback in self.cleanup_callbacks:
            cleanup_callback()

        # If not setup
        if self.api is None:
            return False

        self.api.callback_unsubscribe(self.async_notify_update)  # type: ignore[arg-type]
        await self.api.stop()
        self.api = None

        # Wait for any running tasks to complete
        await asyncio.wait(self.tasks)

        return True

    async def async_notify_update(self, update_type: aiopulse.UpdateType) -> None:
        """Evaluate entities when hub reports that update has occurred."""
        LOGGER.debug("Hub %s updated", update_type.name)

        if update_type is aiopulse.UpdateType.rollers:
            if TYPE_CHECKING:
                assert self.api is not None
            await update_devices(self.hass, self.config_entry, self.api.rollers)
            self.hass.config_entries.async_update_entry(
                self.config_entry, title=self.title
            )

            async_dispatcher_send(
                self.hass, ACMEDA_HUB_UPDATE.format(self.config_entry.entry_id)
            )
