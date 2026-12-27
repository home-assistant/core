"""Tests for the NAD Infrared config flow."""

from typing import override

import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.infrared.config_flow import (
    SECOND_EMITTER_ENTITY_ID,
    InfraredReceiverConsumerConfigFlowTests,
)

from homeassistant.components.nad_infrared.const import (
    CONF_DEVICE_TYPE,
    CONF_INFRARED_ENTITY_ID,
    CONF_INFRARED_RECEIVER_ENTITY_ID,
    DOMAIN,
    NADDeviceType,
)
from homeassistant.config_entries import SOURCE_USER
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from .conftest import MOCK_INFRARED_EMITTER_ENTITY_ID, MOCK_INFRARED_RECEIVER_ENTITY_ID


@pytest.fixture
def has_receiver_entity() -> bool:
    """Use an infrared receiver in the mock config entry, as the base tests expect."""
    return True


class TestInfraredConsumerConfigFlow(InfraredReceiverConsumerConfigFlowTests):
    """Test the infrared config flow steps."""

    DOMAIN = DOMAIN
    EMITTER_KEY = CONF_INFRARED_ENTITY_ID
    RECEIVER_KEY = CONF_INFRARED_RECEIVER_ENTITY_ID

    @override
    @pytest.mark.usefixtures("mock_infrared_emitter_entity")
    @pytest.mark.parametrize(
        ("device_type", "expected_title"),
        [
            (NADDeviceType.RECEIVER, "NAD receiver"),
            (NADDeviceType.AMPLIFIER, "NAD amplifier"),
            (NADDeviceType.TUNER, "NAD tuner"),
            (NADDeviceType.CD_PLAYER, "NAD CD player"),
            (NADDeviceType.CASSETTE_DECK, "NAD cassette deck"),
        ],
    )
    async def test_user_flow(
        self,
        hass: HomeAssistant,
        device_type: NADDeviceType,
        expected_title: str,
    ) -> None:
        """Test the device type menu and step create an entry."""
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_USER}
        )

        assert result["type"] is FlowResultType.MENU
        assert result["step_id"] == "user"
        assert result["menu_options"] == [
            "receiver",
            "amplifier",
            "tuner",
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

    @override
    @pytest.mark.usefixtures("mock_infrared_emitter_entity")
    async def test_user_flow_already_configured(
        self, hass: HomeAssistant, mock_config_entry: MockConfigEntry
    ) -> None:
        """Test the user flow aborts when the device type already uses the emitter."""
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
        self, hass: HomeAssistant, mock_config_entry: MockConfigEntry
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

    @pytest.mark.usefixtures("mock_second_infrared_emitter")
    async def test_reconfigure_flow_other_device_type_same_emitter(
        self, hass: HomeAssistant, init_integration: MockConfigEntry
    ) -> None:
        """Test reconfigure can choose an emitter another device type uses."""
        MockConfigEntry(
            domain=DOMAIN,
            data={
                CONF_DEVICE_TYPE: NADDeviceType.AMPLIFIER,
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
        assert result["reason"] == "reconfigure_successful"
        assert init_integration.data == {
            CONF_DEVICE_TYPE: NADDeviceType.RECEIVER,
            CONF_INFRARED_ENTITY_ID: SECOND_EMITTER_ENTITY_ID,
        }

    @override
    @pytest.mark.usefixtures(
        "mock_infrared_emitter_entity", "mock_infrared_receiver_entity"
    )
    async def test_user_flow_without_receiver(self, hass: HomeAssistant) -> None:
        """Test the user flow creates an entry without an infrared receiver."""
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

        assert result["type"] is FlowResultType.CREATE_ENTRY
        assert result["data"] == {
            CONF_DEVICE_TYPE: NADDeviceType.RECEIVER,
            CONF_INFRARED_ENTITY_ID: MOCK_INFRARED_EMITTER_ENTITY_ID,
        }

    @pytest.mark.usefixtures(
        "mock_infrared_emitter_entity", "mock_infrared_receiver_entity"
    )
    @pytest.mark.parametrize(
        "device_type",
        [
            NADDeviceType.RECEIVER,
            NADDeviceType.AMPLIFIER,
            NADDeviceType.CD_PLAYER,
            NADDeviceType.CASSETTE_DECK,
        ],
    )
    async def test_user_flow_with_receiver(
        self, hass: HomeAssistant, device_type: NADDeviceType
    ) -> None:
        """Test the user flow stores the infrared receiver for a media player."""
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_USER}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"next_step_id": device_type.value}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={
                CONF_INFRARED_ENTITY_ID: MOCK_INFRARED_EMITTER_ENTITY_ID,
                CONF_INFRARED_RECEIVER_ENTITY_ID: MOCK_INFRARED_RECEIVER_ENTITY_ID,
            },
        )

        assert result["type"] is FlowResultType.CREATE_ENTRY
        assert result["data"] == {
            CONF_DEVICE_TYPE: device_type,
            CONF_INFRARED_ENTITY_ID: MOCK_INFRARED_EMITTER_ENTITY_ID,
            CONF_INFRARED_RECEIVER_ENTITY_ID: MOCK_INFRARED_RECEIVER_ENTITY_ID,
        }

    @pytest.mark.usefixtures(
        "mock_infrared_emitter_entity", "mock_infrared_receiver_entity"
    )
    async def test_user_flow_tuner_has_no_receiver(self, hass: HomeAssistant) -> None:
        """Test the tuner step does not offer an infrared receiver."""
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_USER}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"next_step_id": NADDeviceType.TUNER.value}
        )

        assert result["type"] is FlowResultType.FORM
        assert {str(key) for key in result["data_schema"].schema} == {
            CONF_INFRARED_ENTITY_ID
        }

    @override
    @pytest.mark.usefixtures(
        "mock_infrared_emitter_entity",
        "mock_infrared_receiver_entity",
        "mock_second_infrared_emitter",
    )
    async def test_user_flow_receiver_already_configured(
        self, hass: HomeAssistant, mock_config_entry: MockConfigEntry
    ) -> None:
        """Test the user flow aborts when the device type already uses the receiver."""
        mock_config_entry.add_to_hass(hass)

        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_USER}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"next_step_id": NADDeviceType.RECEIVER.value}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={
                CONF_INFRARED_ENTITY_ID: SECOND_EMITTER_ENTITY_ID,
                CONF_INFRARED_RECEIVER_ENTITY_ID: MOCK_INFRARED_RECEIVER_ENTITY_ID,
            },
        )

        assert result["type"] is FlowResultType.ABORT
        assert result["reason"] == "already_configured"

    @pytest.mark.usefixtures(
        "mock_infrared_emitter_entity", "mock_infrared_receiver_entity"
    )
    async def test_user_flow_other_device_type_same_receiver(
        self, hass: HomeAssistant, mock_config_entry: MockConfigEntry
    ) -> None:
        """Test another device type can share a receiver that is already in use."""
        mock_config_entry.add_to_hass(hass)

        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_USER}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"next_step_id": NADDeviceType.CD_PLAYER.value}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={
                CONF_INFRARED_ENTITY_ID: MOCK_INFRARED_EMITTER_ENTITY_ID,
                CONF_INFRARED_RECEIVER_ENTITY_ID: MOCK_INFRARED_RECEIVER_ENTITY_ID,
            },
        )

        assert result["type"] is FlowResultType.CREATE_ENTRY

    @pytest.mark.parametrize("device_type", [NADDeviceType.TUNER], indirect=True)
    @pytest.mark.parametrize("has_receiver_entity", [False])
    async def test_reconfigure_flow_tuner_has_no_receiver(
        self, hass: HomeAssistant, init_integration: MockConfigEntry
    ) -> None:
        """Test reconfiguring a tuner does not offer an infrared receiver."""
        result = await init_integration.start_reconfigure_flow(hass)

        assert result["type"] is FlowResultType.FORM
        assert {str(key) for key in result["data_schema"].schema} == {
            CONF_INFRARED_ENTITY_ID
        }
