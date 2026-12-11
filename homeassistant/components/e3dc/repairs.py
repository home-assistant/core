"""Repairs for the E3/DC integration."""

from typing import Any

from homeassistant.components.repairs import FlowType, RepairsFlow, RepairsFlowResult
from homeassistant.config_entries import SOURCE_RECONFIGURE
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir

from .const import DOMAIN


class SerialMismatchRepairFlow(RepairsFlow):
    """Open the reconfigure flow of an entry that found another power station."""

    def __init__(self, entry_id: str) -> None:
        """Initialize the repair flow."""
        self._entry_id = entry_id

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> RepairsFlowResult:
        """Handle the first step of the repair flow."""
        return await self.async_step_confirm()

    async def async_step_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> RepairsFlowResult:
        """Show the serial numbers, then open the reconfigure flow."""
        # A reload with the right power station removes the issue while the flow is open
        issue = ir.async_get(self.hass).async_get_issue(self.handler, self.issue_id)
        if issue is None:
            return self.async_abort(reason="issue_resolved")
        if user_input is None:
            return self.async_show_form(
                step_id="confirm",
                description_placeholders=issue.translation_placeholders,
            )
        # Aborting keeps the issue until the reload after a successful reconfigure
        # removes it
        return self.async_abort(
            reason="reconfigure",
            next_flow=(FlowType.CONFIG_FLOW, await self._async_reconfigure()),
        )

    async def _async_reconfigure(self) -> str:
        """Return the ID of the entry's reconfigure flow, starting one if needed."""
        for flow in self.hass.config_entries.flow.async_progress_by_handler(
            DOMAIN,
            match_context={"source": SOURCE_RECONFIGURE, "entry_id": self._entry_id},
        ):
            return flow["flow_id"]
        result = await self.hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": SOURCE_RECONFIGURE, "entry_id": self._entry_id},
        )
        return result["flow_id"]


async def async_create_fix_flow(
    hass: HomeAssistant,
    issue_id: str,
    data: dict[str, str | int | float | None] | None,
) -> RepairsFlow:
    """Create the repair flow for the only fixable issue, the serial number mismatch."""
    return SerialMismatchRepairFlow(issue_id.removeprefix("serial_mismatch_"))
