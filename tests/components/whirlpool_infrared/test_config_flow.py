"""Tests for the Whirlpool Infrared config flow."""

import pytest
from pytest_homeassistant.common import MockConfigEntry, get_schema_suggested_value
from pytest_homeassistant.components.infrared import (
    EMITTER_ENTITY_ID as MOCK_INFRARED_EMITTER_ENTITY_ID,
)
from pytest_homeassistant.components.infrared.config_flow import (
    InfraredReceiverConsumerConfigFlowTests,
)

from homeassistant.components.climate import HVACMode
from homeassistant.components.whirlpool_infrared.const import (
    CONF_HVAC_MODES,
    CONF_INFRARED_EMITTER_ENTITY_ID,
    CONF_INFRARED_RECEIVER_ENTITY_ID,
    DEFAULT_HVAC_MODES,
    DOMAIN,
)
from homeassistant.config_entries import SOURCE_USER, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType, InvalidData
from homeassistant.helpers import entity_registry as er


class TestInfraredConsumerConfigFlow(InfraredReceiverConsumerConfigFlowTests):
    """Test the infrared config flow steps."""

    DOMAIN = DOMAIN
    EMITTER_KEY = CONF_INFRARED_EMITTER_ENTITY_ID
    RECEIVER_KEY = CONF_INFRARED_RECEIVER_ENTITY_ID
    ENTRY_TITLE = "Whirlpool AC via Test IR emitter"
    USER_INPUT = {CONF_HVAC_MODES: [HVACMode.COOL, HVACMode.DRY]}
    RECONFIGURE_INPUT = {CONF_HVAC_MODES: [HVACMode.COOL, HVACMode.DRY]}


@pytest.mark.usefixtures("mock_infrared_emitter_entity")
async def test_user_flow_requires_hvac_mode(hass: HomeAssistant) -> None:
    """Test the flow rejects an empty list of supported modes."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    with pytest.raises(InvalidData) as err:
        await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={
                CONF_INFRARED_EMITTER_ENTITY_ID: MOCK_INFRARED_EMITTER_ENTITY_ID,
                CONF_HVAC_MODES: [],
            },
        )

    assert err.value.schema_errors == {CONF_HVAC_MODES: "no_hvac_modes"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            CONF_INFRARED_EMITTER_ENTITY_ID: MOCK_INFRARED_EMITTER_ENTITY_ID,
            CONF_HVAC_MODES: [HVACMode.COOL, HVACMode.DRY],
        },
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.usefixtures("mock_infrared_emitter_entity")
async def test_user_flow_title_from_entity_name(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test the entry title uses a name the user gave the emitter."""
    entity_registry.async_update_entity(
        MOCK_INFRARED_EMITTER_ENTITY_ID, name="AC IR emitter"
    )

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            CONF_INFRARED_EMITTER_ENTITY_ID: MOCK_INFRARED_EMITTER_ENTITY_ID,
            CONF_HVAC_MODES: [HVACMode.COOL, HVACMode.DRY],
        },
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Whirlpool AC via AC IR emitter"


async def test_reconfigure_flow_change_hvac_modes(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """Test reconfiguring changes the supported modes."""
    result = await init_integration.start_reconfigure_flow(hass)

    assert (
        get_schema_suggested_value(result["data_schema"].schema, CONF_HVAC_MODES)
        == DEFAULT_HVAC_MODES
    )

    user_input = {
        CONF_INFRARED_EMITTER_ENTITY_ID: MOCK_INFRARED_EMITTER_ENTITY_ID,
        CONF_HVAC_MODES: [HVACMode.FAN_ONLY],
    }
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input=user_input
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert init_integration.data == user_input
    assert init_integration.state is ConfigEntryState.LOADED


@pytest.mark.usefixtures(
    "mock_infrared_emitter_entity", "mock_infrared_receiver_entity"
)
async def test_reconfigure_flow_requires_hvac_mode(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test reconfigure rejects an empty list of supported modes."""
    mock_config_entry.add_to_hass(hass)

    result = await mock_config_entry.start_reconfigure_flow(hass)

    with pytest.raises(InvalidData) as err:
        await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={
                CONF_INFRARED_EMITTER_ENTITY_ID: MOCK_INFRARED_EMITTER_ENTITY_ID,
                CONF_HVAC_MODES: [],
            },
        )

    assert err.value.schema_errors == {CONF_HVAC_MODES: "no_hvac_modes"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            CONF_INFRARED_EMITTER_ENTITY_ID: MOCK_INFRARED_EMITTER_ENTITY_ID,
            CONF_HVAC_MODES: [HVACMode.COOL, HVACMode.DRY],
        },
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
