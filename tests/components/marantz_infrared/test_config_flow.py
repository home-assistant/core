"""Tests for the Marantz Infrared config flow."""

import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.infrared.config_flow import (
    InfraredConsumerConfigFlowTests,
)

from homeassistant.components.marantz_infrared.const import (
    CONF_INFRARED_EMITTER_ENTITY_ID,
    DOMAIN,
)
from homeassistant.config_entries import SOURCE_USER
from homeassistant.const import CONF_MODEL
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from .conftest import MOCK_INFRARED_EMITTER_ENTITY_ID, MOCK_MODEL


class TestInfraredConsumerConfigFlow(InfraredConsumerConfigFlowTests):
    """Test the infrared config flow steps."""

    DOMAIN = DOMAIN
    EMITTER_KEY = CONF_INFRARED_EMITTER_ENTITY_ID
    ENTRY_TITLE = "PM6006 Integrated Amplifier"
    USER_INPUT = {CONF_MODEL: MOCK_MODEL}


@pytest.mark.usefixtures("mock_infrared_emitter_entity")
async def test_user_flow_same_emitter_other_model(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test another model can use the emitter of an existing entry."""
    mock_config_entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            CONF_MODEL: "generic_amplifier",
            CONF_INFRARED_EMITTER_ENTITY_ID: MOCK_INFRARED_EMITTER_ENTITY_ID,
        },
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Generic Amplifier"


@pytest.mark.usefixtures("mock_infrared_emitter_entity")
@pytest.mark.parametrize(
    ("model", "expected_title"),
    [
        ("generic_amplifier", "Generic Amplifier"),
        ("pm6006_integrated_amplifier", "PM6006 Integrated Amplifier"),
    ],
)
async def test_user_flow_title_from_model(
    hass: HomeAssistant, model: str, expected_title: str
) -> None:
    """Test config entry title is the model name."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            CONF_MODEL: model,
            CONF_INFRARED_EMITTER_ENTITY_ID: MOCK_INFRARED_EMITTER_ENTITY_ID,
        },
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == expected_title
