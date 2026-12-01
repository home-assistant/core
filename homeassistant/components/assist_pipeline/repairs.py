"""Repairs for the Assist pipeline integration."""

import logging
from typing import Any, override

from homeassistant.components.repairs import ConfirmRepairFlow, RepairsFlowResult
from homeassistant.core import HomeAssistant

from .debug_recording import (
    DATA_DEBUG_RECORDINGS,
    DebugRecordings,
    delete_debug_recordings,
)

_LOGGER = logging.getLogger(__name__)


class DebugRecordingsRepairFlow(ConfirmRepairFlow):
    """Delete the debug recordings left behind after the user confirms."""

    def __init__(self, debug_recordings: DebugRecordings) -> None:
        """Initialize the flow."""
        self._debug_recordings = debug_recordings

    @override
    async def async_step_confirm(
        self, user_input: dict[str, str] | None = None
    ) -> RepairsFlowResult:
        """Handle the confirm step of the fix flow."""
        if user_input is None:
            return await super().async_step_confirm()

        debug_recordings = self._debug_recordings
        try:
            for recording_dir in debug_recordings.left_over_dirs:
                await self.hass.async_add_executor_job(
                    delete_debug_recordings,
                    recording_dir,
                    debug_recordings.other_dirs(recording_dir),
                )
        except OSError:
            _LOGGER.exception("Could not delete the debug recordings")
            return self.async_abort(reason="delete_failed")
        finally:
            # Also after a failure, as some recordings may be deleted already.
            await debug_recordings.async_check_left_over()
        return self.async_create_entry(data={})


async def async_create_fix_flow(
    hass: HomeAssistant, issue_id: str, data: dict[str, Any] | None
) -> DebugRecordingsRepairFlow:
    """Create a fix flow for the debug recordings left behind."""
    return DebugRecordingsRepairFlow(hass.data[DATA_DEBUG_RECORDINGS])
