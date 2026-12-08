"""Tests for the Sony Infrared config flow."""

import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.infrared import EMITTER_ENTITY_ID
from pytest_homeassistant.components.infrared.common import MockInfraredEmitterEntity
from pytest_homeassistant.components.infrared.config_flow import (
    InfraredConsumerConfigFlowTests,
)

from homeassistant.components.infrared import DATA_COMPONENT as INFRARED_DATA_COMPONENT
from homeassistant.components.sony_infrared.const import (
    CONF_DEVICE_TYPE,
    CONF_INFRARED_ENTITY_ID,
    DOMAIN,
    SonyDeviceType,
)
from homeassistant.config_entries import SOURCE_USER
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er

UNREGISTERED_EMITTER_ENTITY_ID = "infrared.unregistered_ir_emitter"


class TestInfraredConsumerConfigFlow(InfraredConsumerConfigFlowTests):
    """Test the infrared config flow steps for a TV."""

    DOMAIN = DOMAIN
    EMITTER_KEY = CONF_INFRARED_ENTITY_ID
    ENTRY_TITLE = "Sony TV via Test IR emitter"
    USER_INPUT = {CONF_DEVICE_TYPE: SonyDeviceType.TV}


class TestBlurayInfraredConsumerConfigFlow(InfraredConsumerConfigFlowTests):
    """Test the infrared config flow steps for a Blu-ray player."""

    DOMAIN = DOMAIN
    EMITTER_KEY = CONF_INFRARED_ENTITY_ID
    ENTRY_TITLE = "Sony Blu-ray via Test IR emitter"
    USER_INPUT = {CONF_DEVICE_TYPE: SonyDeviceType.BLURAY}

    @pytest.fixture
    def device_type(self) -> SonyDeviceType:
        """Return the device type of the config entry."""
        return SonyDeviceType.BLURAY


@pytest.mark.usefixtures("mock_infrared_emitter_entity", "mock_setup_entry")
@pytest.mark.parametrize(
    ("device_type", "new_device_type"),
    [
        pytest.param(SonyDeviceType.TV, SonyDeviceType.BLURAY, id="add_bluray"),
        pytest.param(SonyDeviceType.BLURAY, SonyDeviceType.TV, id="add_tv"),
    ],
)
async def test_user_flow_other_device_type_same_emitter(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    new_device_type: SonyDeviceType,
) -> None:
    """Test a different device type can use an emitter that is already in use."""
    mock_config_entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            CONF_DEVICE_TYPE: new_device_type,
            CONF_INFRARED_ENTITY_ID: EMITTER_ENTITY_ID,
        },
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {
        CONF_DEVICE_TYPE: new_device_type,
        CONF_INFRARED_ENTITY_ID: EMITTER_ENTITY_ID,
    }


@pytest.mark.usefixtures("mock_infrared_emitter_entity", "mock_setup_entry")
@pytest.mark.parametrize(
    ("device_type", "device_name"),
    [
        pytest.param(SonyDeviceType.TV, "TV", id="tv"),
        pytest.param(SonyDeviceType.BLURAY, "Blu-ray", id="bluray"),
    ],
)
async def test_user_flow_title_uses_entity_registry_name(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    device_type: SonyDeviceType,
    device_name: str,
) -> None:
    """Test the entry title uses a name the user gave the emitter."""
    entity_registry.async_update_entity(EMITTER_ENTITY_ID, name="Living room blaster")

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            CONF_DEVICE_TYPE: device_type,
            CONF_INFRARED_ENTITY_ID: EMITTER_ENTITY_ID,
        },
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == f"Sony {device_name} via Living room blaster"


@pytest.mark.usefixtures("init_infrared", "mock_setup_entry")
@pytest.mark.parametrize(
    ("device_type", "device_name"),
    [
        pytest.param(SonyDeviceType.TV, "TV", id="tv"),
        pytest.param(SonyDeviceType.BLURAY, "Blu-ray", id="bluray"),
    ],
)
async def test_user_flow_title_falls_back_to_entity_id(
    hass: HomeAssistant, device_type: SonyDeviceType, device_name: str
) -> None:
    """Test the entry title uses the entity ID when it is not in the registry."""
    emitter = MockInfraredEmitterEntity("unregistered_ir_emitter", None)
    emitter._attr_unique_id = None
    emitter.entity_id = UNREGISTERED_EMITTER_ENTITY_ID
    await hass.data[INFRARED_DATA_COMPONENT].async_add_entities([emitter])

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            CONF_DEVICE_TYPE: device_type,
            CONF_INFRARED_ENTITY_ID: UNREGISTERED_EMITTER_ENTITY_ID,
        },
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == f"Sony {device_name} via {UNREGISTERED_EMITTER_ENTITY_ID}"
