"""Test the Honeywell String Lights config flow."""

from pytest_homeassistant.components.radio_frequency.config_flow import (
    RadioFrequencyConsumerConfigFlowTests,
)

from homeassistant.components.honeywell_string_lights.const import (
    CONF_TRANSMITTER,
    DOMAIN,
)


class TestRadioFrequencyConsumerConfigFlow(RadioFrequencyConsumerConfigFlowTests):
    """Test the radio frequency config flow steps."""

    DOMAIN = DOMAIN
    TRANSMITTER_KEY = CONF_TRANSMITTER
    ENTRY_TITLE = "Honeywell String Lights"
