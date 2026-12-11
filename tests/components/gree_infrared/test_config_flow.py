"""Tests for the Gree Infrared config flow."""

import pytest
from pytest_homeassistant.common import MockConfigEntry, get_schema_suggested_value
from pytest_homeassistant.components.infrared import (
    EMITTER_ENTITY_ID as mock_infrared_emitter_entity_id,
)
from pytest_homeassistant.components.infrared.config_flow import (
    InfraredReceiverConsumerConfigFlowTests,
)

from homeassistant.components.climate import HVACMode
from homeassistant.components.gree_infrared.const import (
    CONF_HVAC_MODES,
    CONF_IFEEL_SENSOR_ENTITY_ID,
    CONF_INFRARED_EMITTER_ENTITY_ID,
    CONF_INFRARED_RECEIVER_ENTITY_ID,
    DOMAIN,
    MODEL_GENERIC,
    MODEL_YAP1F,
)
from homeassistant.config_entries import SOURCE_USER, ConfigEntryState
from homeassistant.const import CONF_MODEL, Platform
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType, InvalidData
from homeassistant.helpers import entity_registry as er


class TestInfraredConsumerConfigFlow(InfraredReceiverConsumerConfigFlowTests):
    """Test the infrared config flow steps."""

    DOMAIN = DOMAIN
    EMITTER_KEY = CONF_INFRARED_EMITTER_ENTITY_ID
    RECEIVER_KEY = CONF_INFRARED_RECEIVER_ENTITY_ID
    ENTRY_TITLE = "Gree AC via Test IR emitter"
    USER_INPUT = {
        CONF_HVAC_MODES: [HVACMode.COOL, HVACMode.DRY],
        CONF_MODEL: MODEL_GENERIC,
    }
    RECONFIGURE_INPUT = {
        CONF_HVAC_MODES: [HVACMode.COOL, HVACMode.DRY],
        CONF_MODEL: MODEL_GENERIC,
        CONF_IFEEL_SENSOR_ENTITY_ID: "sensor.room_temp",
    }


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
                CONF_INFRARED_EMITTER_ENTITY_ID: mock_infrared_emitter_entity_id,
                CONF_HVAC_MODES: [],
            },
        )

    assert err.value.schema_errors == {CONF_HVAC_MODES: "no_hvac_modes"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            CONF_INFRARED_EMITTER_ENTITY_ID: mock_infrared_emitter_entity_id,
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
        mock_infrared_emitter_entity_id, name="AC IR emitter"
    )

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            CONF_INFRARED_EMITTER_ENTITY_ID: mock_infrared_emitter_entity_id,
            CONF_HVAC_MODES: [HVACMode.COOL, HVACMode.DRY],
        },
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Gree AC via AC IR emitter"


async def test_reconfigure_flow_change_hvac_modes(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """Test reconfiguring changes the supported modes."""
    result = await init_integration.start_reconfigure_flow(hass)

    assert get_schema_suggested_value(
        result["data_schema"].schema, CONF_HVAC_MODES
    ) == [
        HVACMode.COOL,
        HVACMode.DRY,
    ]

    user_input = {
        CONF_INFRARED_EMITTER_ENTITY_ID: mock_infrared_emitter_entity_id,
        CONF_HVAC_MODES: [HVACMode.FAN_ONLY],
    }
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input=user_input
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert init_integration.data == {**user_input, CONF_MODEL: MODEL_GENERIC}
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
                CONF_INFRARED_EMITTER_ENTITY_ID: mock_infrared_emitter_entity_id,
                CONF_HVAC_MODES: [],
            },
        )

    assert err.value.schema_errors == {CONF_HVAC_MODES: "no_hvac_modes"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            CONF_INFRARED_EMITTER_ENTITY_ID: mock_infrared_emitter_entity_id,
            CONF_HVAC_MODES: [HVACMode.COOL, HVACMode.DRY],
        },
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"


@pytest.mark.usefixtures("mock_infrared_emitter_entity")
async def test_user_flow_yap1f_and_ifeel_sensor(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test configuring YAP1F model with an I-Feel temperature sensor."""
    sensor_entry = entity_registry.async_get_or_create(
        Platform.SENSOR, "test", "room_temp", suggested_object_id="room_temp"
    )
    hass.states.async_set(
        sensor_entry.entity_id, "22.5", {"device_class": "temperature"}
    )

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            CONF_INFRARED_EMITTER_ENTITY_ID: mock_infrared_emitter_entity_id,
            CONF_MODEL: MODEL_YAP1F,
            CONF_IFEEL_SENSOR_ENTITY_ID: sensor_entry.entity_id,
            CONF_HVAC_MODES: [HVACMode.COOL, HVACMode.HEAT],
        },
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_MODEL] == MODEL_YAP1F
    assert result["data"][CONF_IFEEL_SENSOR_ENTITY_ID] == sensor_entry.entity_id


async def test_reconfigure_flow_switch_model_and_ifeel_sensor(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test reconfiguring between Generic and YAP1F profiles."""
    sensor_entry = entity_registry.async_get_or_create(
        Platform.SENSOR, "test", "hall_temp", suggested_object_id="hall_temp"
    )
    hass.states.async_set(
        sensor_entry.entity_id, "21.0", {"device_class": "temperature"}
    )

    result = await init_integration.start_reconfigure_flow(hass)
    assert get_schema_suggested_value(result["data_schema"].schema, CONF_MODEL) is None

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            CONF_INFRARED_EMITTER_ENTITY_ID: mock_infrared_emitter_entity_id,
            CONF_MODEL: MODEL_YAP1F,
            CONF_IFEEL_SENSOR_ENTITY_ID: sensor_entry.entity_id,
            CONF_HVAC_MODES: [HVACMode.COOL, HVACMode.DRY],
        },
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert init_integration.data[CONF_MODEL] == MODEL_YAP1F
    assert init_integration.data[CONF_IFEEL_SENSOR_ENTITY_ID] == sensor_entry.entity_id

    result = await init_integration.start_reconfigure_flow(hass)
    assert (
        get_schema_suggested_value(result["data_schema"].schema, CONF_MODEL)
        == MODEL_YAP1F
    )
    assert (
        get_schema_suggested_value(
            result["data_schema"].schema, CONF_IFEEL_SENSOR_ENTITY_ID
        )
        == sensor_entry.entity_id
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            CONF_INFRARED_EMITTER_ENTITY_ID: mock_infrared_emitter_entity_id,
            CONF_MODEL: MODEL_GENERIC,
            CONF_HVAC_MODES: [HVACMode.COOL, HVACMode.DRY],
        },
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert init_integration.data[CONF_MODEL] == MODEL_GENERIC
    assert CONF_IFEEL_SENSOR_ENTITY_ID not in init_integration.data
