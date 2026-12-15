"""Repairs for Energy."""

import logging
from typing import override

from homeassistant.components.repairs import (
    ConfirmRepairFlow,
    RepairsFlow,
    RepairsFlowResult,
)
from homeassistant.core import HomeAssistant
from homeassistant.util.file import WriteError

from .const import THERMAL_STORAGE_CORRUPT
from .data import ThermalSystemError, async_get_manager

_LOGGER = logging.getLogger(__name__)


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
            abort_reason = await manager.async_recover_thermal_storage()
        except OSError, WriteError, ThermalSystemError:
            _LOGGER.warning("Unable to reset thermal system storage", exc_info=True)
            form = await super().async_step_confirm()
            form["errors"] = {"base": "write_failed"}
            return form
        if abort_reason is not None:
            return self.async_abort(reason=abort_reason)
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
