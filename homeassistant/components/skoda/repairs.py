"""Repairs for the Škoda integration."""

import probatio

from homeassistant.components.repairs import RepairsFlow, RepairsFlowResult
from homeassistant.core import HomeAssistant

from .config_flow import SPIN_SELECTOR, is_valid_spin, normalize_spin
from .const import CONF_SPIN

STEP_SPIN_DATA_SCHEMA = probatio.Schema({probatio.Required(CONF_SPIN): SPIN_SELECTOR})


class SpinMissingRepairFlow(RepairsFlow):
    """Ask for the S-PIN the vehicle needs for some of its functions."""

    def __init__(self, entry_id: str) -> None:
        """Initialize the flow."""
        self.entry_id = entry_id

    async def async_step_init(
        self, user_input: dict[str, str] | None = None
    ) -> RepairsFlowResult:
        """Handle the first step of the fix flow."""
        return await self.async_step_spin()

    async def async_step_spin(
        self, user_input: dict[str, str] | None = None
    ) -> RepairsFlowResult:
        """Store the S-PIN and reload the config entry."""
        entry = self.hass.config_entries.async_get_known_entry(self.entry_id)
        errors: dict[str, str] = {}

        if user_input is not None:
            spin = normalize_spin(user_input)
            if not is_valid_spin(spin):
                errors[CONF_SPIN] = "invalid_spin"
            else:
                self.hass.config_entries.async_update_entry(
                    entry, options={**entry.options, CONF_SPIN: spin}
                )
                self.hass.config_entries.async_schedule_reload(entry.entry_id)
                return self.async_create_entry(data={})

        return self.async_show_form(
            step_id="spin",
            data_schema=STEP_SPIN_DATA_SCHEMA,
            errors=errors,
            description_placeholders={"name": entry.title},
        )


async def async_create_fix_flow(
    hass: HomeAssistant,
    issue_id: str,
    data: dict[str, str | int | float | None] | None,
) -> RepairsFlow:
    """Create the flow that fixes a repair issue."""
    assert data is not None
    entry_id = data["entry_id"]
    assert isinstance(entry_id, str)
    return SpinMissingRepairFlow(entry_id)
