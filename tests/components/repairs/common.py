"""Common Mock Repair Flows."""

from typing import Any

import probatio

from homeassistant.components.repairs import (
    FlowType,
    RepairsFlow,
    RepairsFlowResult,
    repairs_flow_manager,
)
import homeassistant.helpers.issue_registry as ir


class MockFixFlowNextFlowRepairsFlow(RepairsFlow):
    """Mock RepairsFlow for testing repairs flow that continue in other repairs flows."""

    _step_confirm_call_count = 0

    async def async_step_init(
        self, user_input: dict[str, Any] | None
    ) -> RepairsFlowResult:
        """Start a flow."""
        return await self.async_step_confirm(None)

    async def async_step_confirm(
        self, user_input: dict[str, Any] | None
    ) -> RepairsFlowResult:
        """Complete the mock repairs flow."""
        if user_input is not None or self._step_confirm_call_count > 0:
            if self.data is None or "continue_in_same_flow" not in self.data:
                repairs = repairs_flow_manager(self.hass)
                next_flow = await repairs.async_init(
                    "fake_integration", context={"issue_id": "issue_1"}
                )
                if self.data is not None and "remove_issue" in self.data:
                    ir.async_delete_issue(self.hass, "fake_integration", "issue_1")
            else:
                next_flow = {"flow_id": self.flow_id}
            return self.async_abort(
                reason="next_flow",
                next_flow=(FlowType.REPAIRS_FLOW, next_flow["flow_id"]),
            )
        self._step_confirm_call_count += 1  # Allow a GET to run block above
        return self.async_show_form(
            step_id="confirm",
            data_schema=probatio.Schema({}),
        )
