"""IRM KMI Repair flow to delete configuration entries that are not in Belgium or Luxembourg."""

import probatio

from homeassistant.components.repairs import RepairsFlow, RepairsFlowResult
from homeassistant.core import HomeAssistant


class OutOfBeLuxRepairFlow(RepairsFlow):
    """Delete the configuration entry for location outside Belgium or Luxembourg."""

    async def async_step_init(
        self, user_input: dict[str, str] | None = None
    ) -> RepairsFlowResult:
        """Handle the first step of the fix flow."""
        return await self.async_step_confirm()

    async def async_step_confirm(
        self, user_input: dict[str, str] | None = None
    ) -> RepairsFlowResult:
        """Ask the user to confirm, then delete the config entry."""
        assert self.data is not None
        if user_input is not None:
            entry_id: str = str(self.data["config_entry_id"])
            await self.hass.config_entries.async_remove(entry_id)
            return self.async_create_entry(data={})

        return self.async_show_form(
            step_id="confirm",
            description_placeholders={"location": str(self.data["location"])},
            data_schema=probatio.Schema({}),
        )


async def async_create_fix_flow(
    hass: HomeAssistant,
    issue_id: str,
    data: dict[str, str | int | float | None] | None,
) -> OutOfBeLuxRepairFlow:
    """Create flow."""
    return OutOfBeLuxRepairFlow()
