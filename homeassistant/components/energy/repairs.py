"""Repairs for Energy."""

from typing import override

import probatio

from homeassistant.components.repairs import (
    ConfirmRepairFlow,
    RepairsFlow,
    RepairsFlowResult,
)
from homeassistant.core import HomeAssistant
from homeassistant.util.file import WriteError

from .const import THERMAL_STORAGE_CORRUPT
from .data import ThermalSystemError, async_get_manager


class ThermalStorageRepairFlow(ConfirmRepairFlow):
    """Confirm a reset of quarantined thermal storage."""

    @override
    async def async_step_confirm(
        self, user_input: dict[str, str] | None = None
    ) -> RepairsFlowResult:
        """Reset the thermal store after confirmation."""
        if user_input is None:
            return await super().async_step_confirm()

        manager = await async_get_manager(self.hass)
        try:
            recovered = await manager.async_recover_thermal_storage()
        except OSError, WriteError, ThermalSystemError:
            return self.async_show_form(
                step_id="confirm",
                data_schema=probatio.Schema({}),
                errors={"base": "write_failed"},
            )
        if not recovered:
            return self.async_abort(reason="no_longer_quarantined")
        return self.async_create_entry(data={})


async def async_create_fix_flow(
    hass: HomeAssistant,
    issue_id: str,
    data: dict[str, str | int | float | None] | None,
) -> RepairsFlow:
    """Create an Energy repair flow."""
    if issue_id == THERMAL_STORAGE_CORRUPT:
        return ThermalStorageRepairFlow()
    return ConfirmRepairFlow()
