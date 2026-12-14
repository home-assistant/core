"""Tests for the Persang Infrared config flow."""

from pytest_homeassistant.components.infrared.config_flow import (
    InfraredConsumerConfigFlowTests,
)

from homeassistant.components.persang_infrared.const import (
    CONF_INFRARED_EMITTER_ENTITY_ID,
    DOMAIN,
)


class TestInfraredConsumerConfigFlow(InfraredConsumerConfigFlowTests):
    """Test the infrared config flow steps."""

    DOMAIN = DOMAIN
    EMITTER_KEY = CONF_INFRARED_EMITTER_ENTITY_ID
    ENTRY_TITLE = "Persang speaker"
