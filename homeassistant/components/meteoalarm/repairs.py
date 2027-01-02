"""Repairs for the MeteoAlarm integration."""

from typing import TYPE_CHECKING, Any

import probatio

from homeassistant.components.repairs import FlowType, RepairsFlow, RepairsFlowResult
from homeassistant.config_entries import SOURCE_RECONFIGURE
from homeassistant.core import HomeAssistant, callback
from homeassistant.data_entry_flow import FlowResultType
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
from .coordinator import MeteoAlarmConfigEntry


class PartialProvinceRepairFlow(RepairsFlow):
    """Pick the whole area name for a partial region name, or use a location."""

    _entry: MeteoAlarmConfigEntry

    def __init__(self, issue_data: dict[str, Any]) -> None:
        """Initialize the flow."""
        self._issue_data = issue_data
        self._entry_id: str = issue_data["entry_id"]
        self._areas: list[str] = issue_data["areas"].split(AREA_SEPARATOR)

    @callback
    def _async_check_entry(self) -> str | None:
        """Get the entry, returning an abort reason if the issue is outdated."""
        entry = self.hass.config_entries.async_get_entry(self._entry_id)
        if entry is None:
            return "entry_removed"
        # The areas are only for the region the issue was raised for
        if not same_region(entry.data, self._issue_data):
            return "region_changed"
        self._entry = entry
        return None

    def _placeholders(self) -> dict[str, str]:
        """Return the placeholders for the texts."""
        return {
            "title": self._entry.title,
            "province": self._entry.data[CONF_PROVINCE],
            "version": PARTIAL_PROVINCE_BREAKS_IN_HA_VERSION.removesuffix(".0"),
        }

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> RepairsFlowResult:
        """Ask whether to pick an area or to use the home location."""
        if reason := self._async_check_entry():
            return self.async_abort(reason=reason)
        return self.async_show_menu(
            step_id="init",
            menu_options=["pick_area", "home_location"],
            description_placeholders=self._placeholders(),
        )

    async def async_step_pick_area(
        self, user_input: dict[str, Any] | None = None
    ) -> RepairsFlowResult:
        """Show the areas, and the current name to keep it."""
        if reason := self._async_check_entry():
            return self.async_abort(reason=reason)

        if user_input is not None:
            if not apply_province(self.hass, self._entry, user_input[CONF_PROVINCE]):
                return self.async_abort(reason="already_configured")
            return self.async_create_entry(data={})

        return self.async_show_form(
            step_id="pick_area",
            data_schema=probatio.Schema(
                {
                    probatio.Required(CONF_PROVINCE): SelectSelector(
                        SelectSelectorConfig(
                            options=[*self._areas, self._entry.data[CONF_PROVINCE]],
                            mode=SelectSelectorMode.LIST,
                        )
                    )
                }
            ),
            description_placeholders=self._placeholders(),
        )

    async def async_step_home_location(
        self, user_input: dict[str, Any] | None = None
    ) -> RepairsFlowResult:
        """Continue in the reconfigure flow's location form, which starts at home."""
        if reason := self._async_check_entry():
            return self.async_abort(reason=reason)

        flow_manager = self.hass.config_entries.flow
        result = await flow_manager.async_init(
            DOMAIN,
            context={"source": SOURCE_RECONFIGURE, "entry_id": self._entry_id},
        )
        if result["type"] is FlowResultType.ABORT:
            # For example, the entry was disabled while the menu was open
            return self.async_abort(reason="cannot_reconfigure")
        await flow_manager.async_configure(
            result["flow_id"], {"next_step_id": "location"}
        )
        # Aborting keeps the issue until the location is saved
        return self.async_abort(
            reason="reconfigure_started",
            next_flow=(FlowType.CONFIG_FLOW, result["flow_id"]),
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
