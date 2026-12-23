"""Repairs for the Assist pipeline."""

from typing import override

from homeassistant.components.repairs import (
    ConfirmRepairFlow,
    RepairsFlow,
    RepairsFlowResult,
)
from homeassistant.core import HomeAssistant

from .debug_recording import KEY_DEBUG_RECORDING


class DebugRecordingDirectoryRepairFlow(ConfirmRepairFlow):
    """Delete what is in the way of the debug recording directory."""

    @override
    async def async_step_confirm(
        self, user_input: dict[str, str] | None = None
    ) -> RepairsFlowResult:
        """Delete the directory and create it again."""
        if user_input is not None:
            try:
                await self.hass.data[
                    KEY_DEBUG_RECORDING
                ].async_reset_default_directory()
            except OSError:
                return self.async_abort(reason="delete_failed")
        return await super().async_step_confirm(user_input)


async def async_create_fix_flow(
    hass: HomeAssistant, issue_id: str, data: dict[str, str | int | float | None] | None
) -> RepairsFlow:
    """Create a flow to fix a repair issue."""
    return DebugRecordingDirectoryRepairFlow()
