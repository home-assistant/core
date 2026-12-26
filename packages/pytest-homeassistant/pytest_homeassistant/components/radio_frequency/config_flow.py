"""Common config flow tests for integrations using RadioFrequencyConsumerConfigFlow."""

from typing import Any, ClassVar
from unittest.mock import Mock

import pytest

from homeassistant.components.radio_frequency import DATA_COMPONENT
from homeassistant.config_entries import SOURCE_USER, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant.common import MockConfigEntry, get_schema_suggested_value

from . import ENTITY_ID
from .common import MockRadioFrequencyEntity

SECOND_ENTITY_ID = "radio_frequency.second_rf_transmitter"


class RadioFrequencyConsumerConfigFlowTests:
    """Tests for the config flow steps of a RadioFrequencyConsumerConfigFlow.

    Subclass it as `TestRadioFrequencyConsumerConfigFlow` in the integration's
    config flow tests and set the class variables. The integration's tests must
    provide a `mock_config_entry` fixture that uses `ENTITY_ID` and matches
    `USER_INPUT`, and an `init_integration` fixture that sets it up. The mock
    transmitter must support the frequency and modulation of the device.
    """

    DOMAIN: ClassVar[str]
    TRANSMITTER_KEY: ClassVar[str]
    # Title of the entry created from USER_INPUT and the mock transmitter
    ENTRY_TITLE: ClassVar[str]
    # User step input besides the transmitter
    USER_INPUT: ClassVar[dict[str, Any]] = {}
    # Reconfigure step input besides the transmitter
    RECONFIGURE_INPUT: ClassVar[dict[str, Any]] = {}

    @pytest.fixture
    async def mock_second_rf_transmitter(
        self, hass: HomeAssistant, init_radio_frequency: None
    ) -> None:
        """Add a second radio frequency transmitter to choose from."""
        await hass.data[DATA_COMPONENT].async_add_entities(
            [
                MockRadioFrequencyEntity(
                    "second_rf_transmitter", name="Second RF transmitter"
                )
            ]
        )

    @pytest.mark.usefixtures("mock_rf_entity")
    async def test_user_flow(self, hass: HomeAssistant) -> None:
        """Test the user flow creates an entry."""
        result = await hass.config_entries.flow.async_init(
            self.DOMAIN, context={"source": SOURCE_USER}
        )

        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "user"

        user_input = {**self.USER_INPUT, self.TRANSMITTER_KEY: ENTITY_ID}
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input
        )

        assert result["type"] is FlowResultType.CREATE_ENTRY
        assert result["title"] == self.ENTRY_TITLE
        assert result["data"] == user_input
        assert result["result"].unique_id is None

    @pytest.mark.usefixtures("mock_rf_entity")
    async def test_user_flow_already_configured(
        self, hass: HomeAssistant, mock_config_entry: MockConfigEntry
    ) -> None:
        """Test the user flow aborts when an entry already uses the transmitter."""
        mock_config_entry.add_to_hass(hass)

        result = await hass.config_entries.flow.async_init(
            self.DOMAIN, context={"source": SOURCE_USER}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {**self.USER_INPUT, self.TRANSMITTER_KEY: ENTITY_ID}
        )

        assert result["type"] is FlowResultType.ABORT
        assert result["reason"] == "already_configured"

    @pytest.mark.usefixtures("mock_rf_receiver_entity")
    async def test_user_flow_no_transmitters(self, hass: HomeAssistant) -> None:
        """Test the user flow aborts when there are no transmitters."""
        result = await hass.config_entries.flow.async_init(
            self.DOMAIN, context={"source": SOURCE_USER}
        )

        assert result["type"] is FlowResultType.ABORT
        assert result["reason"] == "no_transmitters"

    @pytest.mark.usefixtures("init_radio_frequency")
    async def test_user_flow_no_compatible_transmitters(
        self, hass: HomeAssistant
    ) -> None:
        """Test the user flow aborts when no transmitter can send the commands."""
        await hass.data[DATA_COMPONENT].async_add_entities(
            [MockRadioFrequencyEntity("incompatible_rf_transmitter", [])]
        )

        result = await hass.config_entries.flow.async_init(
            self.DOMAIN, context={"source": SOURCE_USER}
        )

        assert result["type"] is FlowResultType.ABORT
        assert result["reason"] == "no_compatible_transmitters"

    @pytest.mark.usefixtures("mock_rf_entity", "mock_second_rf_transmitter")
    @pytest.mark.parametrize(
        "transmitter_entity_id",
        [
            pytest.param(SECOND_ENTITY_ID, id="change_transmitter"),
            pytest.param(ENTITY_ID, id="same_transmitter"),
        ],
    )
    async def test_reconfigure_flow(
        self,
        hass: HomeAssistant,
        init_integration: MockConfigEntry,
        transmitter_entity_id: str,
    ) -> None:
        """Test reconfiguring updates the entry, keeps its other data and reloads it."""
        original_data = dict(init_integration.data)
        original_title = init_integration.title
        unload_callback = Mock(return_value=None)
        init_integration.async_on_unload(unload_callback)

        result = await init_integration.start_reconfigure_flow(hass)

        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "reconfigure"
        schema = result["data_schema"].schema
        assert {str(key) for key in schema} == {
            *self.RECONFIGURE_INPUT,
            self.TRANSMITTER_KEY,
        }
        assert get_schema_suggested_value(schema, self.TRANSMITTER_KEY) == ENTITY_ID

        user_input = {
            **self.RECONFIGURE_INPUT,
            self.TRANSMITTER_KEY: transmitter_entity_id,
        }
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input
        )
        await hass.async_block_till_done()

        assert result["type"] is FlowResultType.ABORT
        assert result["reason"] == "reconfigure_successful"
        assert init_integration.data == {**original_data, **user_input}
        assert init_integration.title == original_title
        unload_callback.assert_called_once()
        assert init_integration.state is ConfigEntryState.LOADED

    @pytest.mark.usefixtures("mock_rf_entity", "mock_second_rf_transmitter")
    async def test_reconfigure_flow_already_configured(
        self, hass: HomeAssistant, mock_config_entry: MockConfigEntry
    ) -> None:
        """Test reconfigure aborts when another entry uses the chosen transmitter."""
        mock_config_entry.add_to_hass(hass)
        original_data = dict(mock_config_entry.data)
        MockConfigEntry(
            domain=self.DOMAIN,
            data={
                **original_data,
                **self.RECONFIGURE_INPUT,
                self.TRANSMITTER_KEY: SECOND_ENTITY_ID,
            },
        ).add_to_hass(hass)

        result = await mock_config_entry.start_reconfigure_flow(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {**self.RECONFIGURE_INPUT, self.TRANSMITTER_KEY: SECOND_ENTITY_ID},
        )

        assert result["type"] is FlowResultType.ABORT
        assert result["reason"] == "already_configured"
        assert mock_config_entry.data == original_data

    @pytest.mark.usefixtures("mock_rf_receiver_entity")
    async def test_reconfigure_flow_no_transmitters(
        self, hass: HomeAssistant, mock_config_entry: MockConfigEntry
    ) -> None:
        """Test reconfigure aborts when there are no transmitters."""
        mock_config_entry.add_to_hass(hass)

        result = await mock_config_entry.start_reconfigure_flow(hass)

        assert result["type"] is FlowResultType.ABORT
        assert result["reason"] == "no_transmitters"
