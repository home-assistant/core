"""Class for helpers and communication with the OverKiz API."""

from collections.abc import Iterable
from datetime import datetime, timedelta
from functools import partial
from typing import Any

from aiohttp import ClientConnectorError, ServerDisconnectedError
from pyoverkiz.enums import OverkizCommand
from pyoverkiz.exceptions import BaseOverkizError
from pyoverkiz.models import Action, Command, Device, StateDefinition

from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import async_call_later

from .const import LOGGER
from .coordinator import OverkizDataUpdateCoordinator

# Delay of a planned refresh, counted from the last request for the device
PLANNED_REFRESH_DELAY = timedelta(seconds=60)


class OverkizExecutor:
    """Representation of an Overkiz device with execution handler."""

    def __init__(
        self, device_url: str, coordinator: OverkizDataUpdateCoordinator
    ) -> None:
        """Initialize the executor."""
        self.device_url = device_url
        self.coordinator = coordinator

    @property
    def device(self) -> Device:
        """Return Overkiz device linked to this entity."""
        return self.coordinator.data[self.device_url]

    def linked_device(self, index: int) -> Device | None:
        """Return Overkiz device sharing the same base url."""
        return self.coordinator.data.get(
            f"{self.device.identifier.base_device_url}#{index}"
        )

    def select_definition_state(self, *states: str) -> StateDefinition | None:
        """Select first existing definition state in a list of states."""
        for state_name in states:
            if state_name in self.device.definition.states:
                return self.device.definition.states[state_name]
        return None

    @callback
    def async_plan_refresh(self, commands: Iterable[str]) -> None:
        """Send refresh commands to the device once, a while after the last request.

        All entities share one planned refresh per device: a new request moves it
        and adds its commands, so a burst of changes sends one execution.
        """
        planned = self.coordinator.planned_refreshes
        cancel, pending = planned.pop(self.device_url, (None, ()))
        if cancel:
            cancel()
        merged = (
            *pending,
            *(command for command in commands if command not in pending),
        )
        planned[self.device_url] = (
            async_call_later(
                self.coordinator.hass,
                PLANNED_REFRESH_DELAY,
                partial(self._async_send_planned_refresh, merged),
            ),
            merged,
        )

    async def _async_send_planned_refresh(
        self, commands: tuple[str, ...], _: datetime
    ) -> None:
        """Send the planned refresh commands the device supports."""
        self.coordinator.planned_refreshes.pop(self.device_url, None)
        # The device may have been removed while the refresh was waiting
        if (device := self.coordinator.data.get(self.device_url)) is None:
            return
        supported = [
            Command(name=command)
            for command in commands
            if device.supports_command(command)
        ]
        if not supported:
            return
        try:
            await self.async_execute_commands(supported)
        except HomeAssistantError as err:
            LOGGER.debug("Planned refresh of %s failed: %s", self.device_url, err)

    async def async_execute_command(self, command_name: str, *args: Any) -> None:
        """Execute device command in async context."""
        parameters = [arg for arg in args if arg is not None]

        await self.async_execute_commands(
            [Command(name=command_name, parameters=parameters)]
        )

    async def async_execute_commands(self, commands: list[Command]) -> None:
        """Execute multiple device commands as a single batch execution.

        The Overkiz API processes all commands in order within a single action group,
        which is required when commands depend on each other.
        """
        if not commands:
            return

        actions = [Action(device_url=self.device.device_url, commands=commands)]

        try:
            exec_id = await self.coordinator.client.execute_action_group(
                label="Home Assistant", actions=actions
            )
        # Catch Overkiz exceptions to support `continue_on_error` functionality
        except BaseOverkizError as exception:
            raise HomeAssistantError(exception) from exception
        except (
            TimeoutError,
            ClientConnectorError,
            ServerDisconnectedError,
        ) as exception:
            raise HomeAssistantError("Failed to connect") from exception

        self.coordinator.async_execution_started(exec_id, actions)

    async def async_cancel_command(
        self, commands_to_cancel: list[OverkizCommand]
    ) -> bool:
        """Cancel running execution by command."""

        # Cancel a running execution. Retrieve executions
        # initiated via Home Assistant from Data Update
        # Coordinator queue
        exec_id = next(
            (
                exec_id
                # Reverse dictionary to cancel the last added execution
                for exec_id, device_commands in reversed(
                    self.coordinator.executions.items()
                )
                for device_command in device_commands
                if device_command.device_url == self.device.device_url
                and device_command.command_name in commands_to_cancel
            ),
            None,
        )

        if exec_id:
            await self.async_cancel_execution(exec_id)
            return True

        # Retrieve executions initiated outside Home Assistant via API
        executions = await self.coordinator.client.get_current_executions()
        exec_id = next(
            (
                execution.id
                for execution in executions
                if execution.action_group
                for action in reversed(execution.action_group.actions)
                for command in action.commands
                if action.device_url == self.device.device_url
                and command.name in commands_to_cancel
            ),
            None,
        )

        if exec_id:
            await self.async_cancel_execution(exec_id)
            return True

        return False

    async def async_cancel_execution(self, exec_id: str) -> None:
        """Cancel running execution via execution id."""
        await self.coordinator.client.cancel_execution(exec_id)
