"""Repairs for the MeteoAlarm integration."""

from typing import TYPE_CHECKING, Any

import probatio

from homeassistant.components.repairs import RepairsFlow, RepairsFlowResult
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.selector import (
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)

from .config_flow import apply_province, same_region
from .const import (
    AREA_SEPARATOR,
    CONF_PROVINCE,
    DOMAIN,
    PARTIAL_PROVINCE_BREAKS_IN_HA_VERSION,
)


class PartialProvinceRepairFlow(RepairsFlow):
    """Pick the whole area name for a region that is only part of one."""

    def __init__(self, issue_data: dict[str, Any]) -> None:
        """Initialize the flow."""
        self._issue_data = issue_data
        self._entry_id: str = issue_data["entry_id"]
        self._areas: list[str] = issue_data["areas"].split(AREA_SEPARATOR)

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> RepairsFlowResult:
        """Start the flow."""
        return await self.async_step_pick_area()

    async def async_step_pick_area(
        self, user_input: dict[str, Any] | None = None
    ) -> RepairsFlowResult:
        """Show the areas, and the current name to keep it."""
        entry = self.hass.config_entries.async_get_entry(self._entry_id)
        if entry is None:
            return self.async_abort(reason="entry_removed")

        # The areas are only for the region the issue was raised for
        if not same_region(entry.data, self._issue_data):
            return self.async_abort(reason="region_changed")

        province = entry.data[CONF_PROVINCE]
        if user_input is not None:
            if not apply_province(self.hass, entry, user_input[CONF_PROVINCE]):
                return self.async_abort(reason="already_configured")
            return self.async_create_entry(data={})

        return self.async_show_form(
            step_id="pick_area",
            data_schema=probatio.Schema(
                {
                    probatio.Required(CONF_PROVINCE): SelectSelector(
                        SelectSelectorConfig(
                            options=[*self._areas, province],
                            mode=SelectSelectorMode.LIST,
                        )
                    )
                }
            ),
            description_placeholders={
                "title": entry.title,
                "province": province,
                "version": PARTIAL_PROVINCE_BREAKS_IN_HA_VERSION.removesuffix(".0"),
            },
        )


async def async_create_fix_flow(
    hass: HomeAssistant,
    issue_id: str,
    data: dict[str, Any] | None,
) -> RepairsFlow:
    """Create a fix flow for a MeteoAlarm issue."""
    if TYPE_CHECKING:
        assert data is not None
    # The issue may have been replaced or deleted while this platform loaded
    if issue := ir.async_get(hass).async_get_issue(DOMAIN, issue_id):
        # Issues saved before they included the region are for the entry's region
        entry = hass.config_entries.async_get_entry(str(data["entry_id"]))
        data = {**(entry.data if entry else {}), **(issue.data or {})}
    return PartialProvinceRepairFlow(data)
