"""Config flow for the Honeywell String Lights integration."""

from typing import Any, override

from rf_protocols import RadioFrequencyCommand
from rf_protocols.codes.honeywell.string_lights import CODES

from homeassistant.components.radio_frequency import RadioFrequencyConsumerConfigFlow

from .const import CONF_TRANSMITTER, DOMAIN


class HoneywellStringLightsConfigFlow(RadioFrequencyConsumerConfigFlow, domain=DOMAIN):
    """Handle a config flow for Honeywell String Lights."""

    VERSION = 1
    MINOR_VERSION = 2
    RF_TRANSMITTER_KEY = CONF_TRANSMITTER

    @override
    async def _async_rf_sample_command(self) -> RadioFrequencyCommand:
        """Return a command of the device, to find the transmitters that can send it."""
        return await CODES.async_load_command("turn_on")

    @override
    async def _async_rf_entry_title(self, user_input: dict[str, Any]) -> str:
        """Return the title of a new entry."""
        return "Honeywell String Lights"
