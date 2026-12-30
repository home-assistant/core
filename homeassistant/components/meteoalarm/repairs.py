"""Repairs for the MeteoAlarm integration."""

from typing import TYPE_CHECKING, Any

import probatio

from homeassistant.components.repairs import RepairsFlow, RepairsFlowResult
from homeassistant.core import HomeAssistant
from homeassistant.helpers.selector import (
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)

from .config_flow import apply_province
from .const import AREA_SEPARATOR, CONF_PROVINCE, PARTIAL_PROVINCE_BREAKS_IN_HA_VERSION
from .coordinator import monitored_area


class PartialProvinceRepairFlow(RepairsFlow):
    """Pick the whole area name for a region that is only part of one."""

    def __init__(self, entry_id: str, areas: list[str]) -> None:
        """Initialize the flow."""
        self._entry_id = entry_id
        self._areas = areas
        self._area: tuple[Any, ...] | None = None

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

        area = monitored_area(entry.data)
        if self._area is None:
            self._area = area
        if area != self._area:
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
    return PartialProvinceRepairFlow(
        str(data["entry_id"]), str(data["areas"]).split(AREA_SEPARATOR)
    )
