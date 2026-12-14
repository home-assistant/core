"""Repairs for the Intesis Modbus integration."""

from typing import TYPE_CHECKING, Any

from homeassistant.components.repairs import FlowType, RepairsFlow, RepairsFlowResult
from homeassistant.config_entries import SOURCE_RECONFIGURE
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir

from .const import DOMAIN
from .coordinator import IntesisConfigEntry


class ReconfigureRepairFlow(RepairsFlow):
    """Explain why the entry cannot be set up, then reconfigure it."""

    def __init__(
        self, entry: IntesisConfigEntry, placeholders: dict[str, str] | None
    ) -> None:
        """Initialize the repair flow."""
        self._entry = entry
        self._placeholders = placeholders

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> RepairsFlowResult:
        """Handle the first step of the repair flow."""
        return await self.async_step_confirm()

    async def async_step_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> RepairsFlowResult:
        """Confirm and start the reconfiguration."""
        if user_input is not None:
            # Aborting keeps the issue until the entry sets up again
            return self.async_abort(
                reason="reconfigure_started",
                next_flow=(FlowType.CONFIG_FLOW, await self._async_reconfigure()),
            )
        return self.async_show_form(
            step_id="confirm", description_placeholders=self._placeholders
        )

    async def _async_reconfigure(self) -> str:
        """Return the ID of the reconfigure flow of the entry, started if needed."""
        for flow in self._entry.async_get_active_flows(self.hass, {SOURCE_RECONFIGURE}):
            return flow["flow_id"]

        result = await self.hass.config_entries.flow.async_init(
            DOMAIN,
            context={
                "source": SOURCE_RECONFIGURE,
                "entry_id": self._entry.entry_id,
            },
        )
        return result["flow_id"]


async def async_create_fix_flow(
    hass: HomeAssistant, issue_id: str, data: dict[str, Any] | None
) -> RepairsFlow:
    """Create the flow that fixes an entry by reconfiguring it."""
    issue = ir.async_get(hass).async_get_issue(DOMAIN, issue_id)
    if TYPE_CHECKING:
        assert issue is not None
        assert issue.config_entry_id is not None
    return ReconfigureRepairFlow(
        hass.config_entries.async_get_known_entry(issue.config_entry_id),
        issue.translation_placeholders,
    )
