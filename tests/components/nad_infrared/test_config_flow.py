"""Tests for the NAD Infrared config flow."""

import pytest
from pytest_homeassistant.common import MockConfigEntry, get_schema_suggested_value
from pytest_homeassistant.components.infrared.common import MockInfraredEmitterEntity

from homeassistant.components.infrared import DATA_COMPONENT as INFRARED_DATA_COMPONENT
from homeassistant.components.nad_infrared.const import (
    CONF_DEVICE_TYPE,
    CONF_INFRARED_ENTITY_ID,
    DOMAIN,
    NADDeviceType,
)
from homeassistant.config_entries import SOURCE_USER, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from .conftest import MOCK_INFRARED_EMITTER_ENTITY_ID

SECOND_EMITTER_ENTITY_ID = "infrared.second_ir_emitter"


@pytest.fixture
async def mock_second_infrared_emitter(
    hass: HomeAssistant, init_infrared: None
) -> None:
    """Add a second infrared emitter to choose from."""
    await hass.data[INFRARED_DATA_COMPONENT].async_add_entities(
        [MockInfraredEmitterEntity("second_ir_emitter", "Second IR emitter")]
    )


@pytest.mark.usefixtures("mock_infrared_emitter_entity")
@pytest.mark.parametrize(
    ("device_type", "expected_title"),
    [
        (NADDeviceType.RECEIVER, "NAD receiver"),
        (NADDeviceType.AMPLIFIER, "NAD amplifier"),
        (NADDeviceType.CD_PLAYER, "NAD CD player"),
        (NADDeviceType.CASSETTE_DECK, "NAD cassette deck"),
    ],
)
async def test_user_flow_success(
    hass: HomeAssistant,
    device_type: NADDeviceType,
    expected_title: str,
) -> None:
    """Test successful user config flow for each device type."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "user"
    assert result["menu_options"] == [
        "receiver",
        "amplifier",
        "cd_player",
        "cassette_deck",
    ]

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": device_type.value}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == device_type.value

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={CONF_INFRARED_ENTITY_ID: MOCK_INFRARED_EMITTER_ENTITY_ID},
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == expected_title
    assert result["data"] == {
        CONF_DEVICE_TYPE: device_type,
        CONF_INFRARED_ENTITY_ID: MOCK_INFRARED_EMITTER_ENTITY_ID,
    }
    assert result["result"].unique_id is None


@pytest.mark.usefixtures("mock_infrared_emitter_entity")
async def test_user_flow_already_configured(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test user flow aborts when the device type already uses the emitter."""
    mock_config_entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": NADDeviceType.RECEIVER.value}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={CONF_INFRARED_ENTITY_ID: MOCK_INFRARED_EMITTER_ENTITY_ID},
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.usefixtures("mock_infrared_emitter_entity")
async def test_user_flow_other_device_type_same_emitter(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test another device type can share an emitter that is already in use."""
    mock_config_entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": NADDeviceType.AMPLIFIER.value}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={CONF_INFRARED_ENTITY_ID: MOCK_INFRARED_EMITTER_ENTITY_ID},
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id is None


@pytest.mark.usefixtures("init_infrared")
async def test_user_flow_no_emitters(hass: HomeAssistant) -> None:
    """Test user flow aborts when no infrared emitters exist."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_infrared_emitters"


@pytest.mark.usefixtures("mock_second_infrared_emitter")
@pytest.mark.parametrize(
    "emitter_entity_id",
    [
        pytest.param(SECOND_EMITTER_ENTITY_ID, id="change_emitter"),
        pytest.param(MOCK_INFRARED_EMITTER_ENTITY_ID, id="same_emitter"),
    ],
)
async def test_reconfigure_flow(
    hass: HomeAssistant, init_integration: MockConfigEntry, emitter_entity_id: str
) -> None:
    """Test reconfiguring changes the emitter and keeps the device type."""
    result = await init_integration.start_reconfigure_flow(hass)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    schema = result["data_schema"].schema
    assert [str(key) for key in schema] == [CONF_INFRARED_ENTITY_ID]
    assert (
        get_schema_suggested_value(schema, CONF_INFRARED_ENTITY_ID)
        == MOCK_INFRARED_EMITTER_ENTITY_ID
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_INFRARED_ENTITY_ID: emitter_entity_id}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert init_integration.data == {
        CONF_DEVICE_TYPE: NADDeviceType.RECEIVER,
        CONF_INFRARED_ENTITY_ID: emitter_entity_id,
    }
    assert init_integration.state is ConfigEntryState.LOADED


@pytest.mark.usefixtures("mock_second_infrared_emitter")
@pytest.mark.parametrize(
    ("other_device_type", "expected_reason", "expected_emitter_entity_id"),
    [
        pytest.param(
            NADDeviceType.RECEIVER,
            "already_configured",
            MOCK_INFRARED_EMITTER_ENTITY_ID,
            id="same_device_type",
        ),
        pytest.param(
            NADDeviceType.AMPLIFIER,
            "reconfigure_successful",
            SECOND_EMITTER_ENTITY_ID,
            id="other_device_type",
        ),
    ],
)
async def test_reconfigure_flow_emitter_in_use(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    other_device_type: NADDeviceType,
    expected_reason: str,
    expected_emitter_entity_id: str,
) -> None:
    """Test reconfigure only aborts when the same device type uses the emitter."""
    MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_DEVICE_TYPE: other_device_type,
            CONF_INFRARED_ENTITY_ID: SECOND_EMITTER_ENTITY_ID,
        },
    ).add_to_hass(hass)

    result = await init_integration.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={CONF_INFRARED_ENTITY_ID: SECOND_EMITTER_ENTITY_ID},
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == expected_reason
    assert init_integration.data == {
        CONF_DEVICE_TYPE: NADDeviceType.RECEIVER,
        CONF_INFRARED_ENTITY_ID: expected_emitter_entity_id,
    }


@pytest.mark.usefixtures("init_infrared")
async def test_reconfigure_flow_no_emitters(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test reconfigure aborts when there are no infrared emitters."""
    mock_config_entry.add_to_hass(hass)

    result = await mock_config_entry.start_reconfigure_flow(hass)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_infrared_emitters"
