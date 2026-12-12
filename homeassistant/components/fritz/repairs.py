"""Repairs for AVM FRITZ!Box Tools."""

from typing import TYPE_CHECKING, override

from homeassistant.components.repairs import (
    ConfirmRepairFlow,
    RepairsFlow,
    RepairsFlowResult,
)
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .const import DOMAIN


class WifiSwitchUniqueIdConflictRepairFlow(ConfirmRepairFlow):
    """Remove the entity holding the new unique ID and migrate the old one."""

    def __init__(self, entry_id: str, old_unique_id: str, new_unique_id: str) -> None:
        """Initialize the flow."""
        self.entry_id = entry_id
        self.old_unique_id = old_unique_id
        self.new_unique_id = new_unique_id

    @override
    async def async_step_confirm(
        self, user_input: dict[str, str] | None = None
    ) -> RepairsFlowResult:
        """Handle the confirm step of a fix flow."""
        if user_input is None:
            return await super().async_step_confirm()

        entity_registry = er.async_get(self.hass)
        if conflict_entity_id := entity_registry.async_get_entity_id(
            Platform.SWITCH, DOMAIN, self.new_unique_id
        ):
            entity_registry.async_remove(conflict_entity_id)
        if entity_id := entity_registry.async_get_entity_id(
            Platform.SWITCH, DOMAIN, self.old_unique_id
        ):
            entity_registry.async_update_entity(
                entity_id, new_unique_id=self.new_unique_id
            )
        self.hass.config_entries.async_schedule_reload(self.entry_id)
        return self.async_create_entry(data={})


async def async_create_fix_flow(
    hass: HomeAssistant,
    issue_id: str,
    data: dict[str, str | int | float | None] | None,
) -> RepairsFlow:
    """Create flow."""
    if TYPE_CHECKING:
        assert data is not None
    entry_id = data["entry_id"]
    old_unique_id = data["old_unique_id"]
    new_unique_id = data["new_unique_id"]
    if TYPE_CHECKING:
        assert isinstance(entry_id, str)
        assert isinstance(old_unique_id, str)
        assert isinstance(new_unique_id, str)
    return WifiSwitchUniqueIdConflictRepairFlow(entry_id, old_unique_id, new_unique_id)
