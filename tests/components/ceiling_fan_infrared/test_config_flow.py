"""Tests for the E27 Fan Light Infrared config flow."""

import pytest
from pytest_homeassistant.components.infrared.common import MockInfraredEmitterEntity
from pytest_homeassistant.components.infrared.config_flow import (
    InfraredConsumerConfigFlowTests,
)

from homeassistant.components.ceiling_fan_infrared.const import (
    CONF_INFRARED_ENTITY_ID,
    DOMAIN,
)
from homeassistant.components.infrared import DATA_COMPONENT
from homeassistant.config_entries import SOURCE_USER
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

UNREGISTERED_EMITTER_ENTITY_ID = "infrared.unregistered_ir_emitter"


class TestInfraredConsumerConfigFlow(InfraredConsumerConfigFlowTests):
    """Test the infrared config flow steps."""

    DOMAIN = DOMAIN
    EMITTER_KEY = CONF_INFRARED_ENTITY_ID
    ENTRY_TITLE = "E27 fan light via Test IR emitter"


@pytest.mark.usefixtures("init_infrared", "mock_setup_entry")
async def test_user_flow_title_falls_back_to_entity_id(hass: HomeAssistant) -> None:
    """Test the entry title uses the entity ID when it is not in the registry."""
    emitter = MockInfraredEmitterEntity("unregistered_ir_emitter", None)
    emitter._attr_unique_id = None
    emitter.entity_id = UNREGISTERED_EMITTER_ENTITY_ID
    await hass.data[DATA_COMPONENT].async_add_entities([emitter])

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={CONF_INFRARED_ENTITY_ID: UNREGISTERED_EMITTER_ENTITY_ID},
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == f"E27 fan light via {UNREGISTERED_EMITTER_ENTITY_ID}"
