"""Guided migration for the legacy Bluetooth LE tracker."""

from typing import Any

import probatio

from homeassistant.components.repairs import RepairsFlow, RepairsFlowResult
from homeassistant.core import HomeAssistant


class LegacyTrackerMigrationFlow(RepairsFlow):
    """Guide the user through replacing legacy trackers."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> RepairsFlowResult:
        """Explain how to prepare for migration."""
        return await self.async_step_prepare()

    async def async_step_prepare(
        self, user_input: dict[str, Any] | None = None
    ) -> RepairsFlowResult:
        """Ask the user to record the existing configuration."""
        if user_input is not None:
            return self.async_abort(reason="migration_actions")
        return self.async_show_form(step_id="prepare", data_schema=probatio.Schema({}))


async def async_create_fix_flow(
    hass: HomeAssistant, issue_id: str, data: dict[str, Any] | None
) -> RepairsFlow:
    """Create the migration guide."""
    if issue_id != "deprecated_yaml":
        raise ValueError(f"Unknown repair issue: {issue_id}")
    return LegacyTrackerMigrationFlow()
