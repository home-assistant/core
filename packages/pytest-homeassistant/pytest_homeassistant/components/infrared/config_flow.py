"""Common config flow tests for integrations using InfraredConsumerConfigFlow."""

from typing import Any, ClassVar, override
from unittest.mock import Mock

import pytest

from homeassistant.components.infrared import DATA_COMPONENT
from homeassistant.config_entries import SOURCE_USER, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant.common import MockConfigEntry, get_schema_suggested_value

from . import EMITTER_ENTITY_ID, RECEIVER_ENTITY_ID
from .common import MockInfraredEmitterEntity, MockInfraredReceiverEntity

SECOND_EMITTER_ENTITY_ID = "infrared.second_ir_emitter"
SECOND_RECEIVER_ENTITY_ID = "infrared.second_ir_receiver"


class InfraredConsumerConfigFlowTests:
    """Tests for the config flow steps of an InfraredConsumerConfigFlow.

    Subclass it as `TestInfraredConsumerConfigFlow` in the integration's config
    flow tests and set the class variables. The integration's tests must provide
    a `mock_config_entry` fixture that uses `EMITTER_ENTITY_ID` and matches
    `USER_INPUT`, and an `init_integration` fixture that sets it up.
    """

    DOMAIN: ClassVar[str]
    EMITTER_KEY: ClassVar[str]
    # Title of the entry created from USER_INPUT and the mock emitter
    ENTRY_TITLE: ClassVar[str]
    # User step input besides the infrared entities
    USER_INPUT: ClassVar[dict[str, Any]] = {}
    # Reconfigure step input besides the infrared entities
    RECONFIGURE_INPUT: ClassVar[dict[str, Any]] = {}

    def _infrared_input(
        self, emitter_entity_id: str = EMITTER_ENTITY_ID
    ) -> dict[str, str]:
        """Return the input that selects the infrared entities."""
        return {self.EMITTER_KEY: emitter_entity_id}

    @pytest.fixture
    async def mock_second_infrared_emitter(
        self, hass: HomeAssistant, init_infrared: None
    ) -> None:
        """Add a second infrared emitter to choose from."""
        await hass.data[DATA_COMPONENT].async_add_entities(
            [MockInfraredEmitterEntity("second_ir_emitter", "Second IR emitter")]
        )

    @pytest.mark.usefixtures(
        "mock_infrared_emitter_entity", "mock_infrared_receiver_entity"
    )
    async def test_user_flow(self, hass: HomeAssistant) -> None:
        """Test the user flow creates an entry."""
        result = await hass.config_entries.flow.async_init(
            self.DOMAIN, context={"source": SOURCE_USER}
        )

        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "user"

        user_input = {**self.USER_INPUT, **self._infrared_input()}
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input
        )

        assert result["type"] is FlowResultType.CREATE_ENTRY
        assert result["title"] == self.ENTRY_TITLE
        assert result["data"] == user_input
        assert result["result"].unique_id is None

    @pytest.mark.usefixtures(
        "mock_infrared_emitter_entity", "mock_infrared_receiver_entity"
    )
    async def test_user_flow_already_configured(
        self, hass: HomeAssistant, mock_config_entry: MockConfigEntry
    ) -> None:
        """Test the user flow aborts when an entry already uses the emitter."""
        mock_config_entry.add_to_hass(hass)

        result = await hass.config_entries.flow.async_init(
            self.DOMAIN, context={"source": SOURCE_USER}
        )
        # Only the emitter, so a receiver conflict can't cause the abort
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {**self.USER_INPUT, self.EMITTER_KEY: EMITTER_ENTITY_ID},
        )

        assert result["type"] is FlowResultType.ABORT
        assert result["reason"] == "already_configured"

    @pytest.mark.usefixtures("mock_infrared_receiver_entity")
    async def test_user_flow_no_emitters(self, hass: HomeAssistant) -> None:
        """Test the user flow aborts when there are no infrared emitters."""
        result = await hass.config_entries.flow.async_init(
            self.DOMAIN, context={"source": SOURCE_USER}
        )

        assert result["type"] is FlowResultType.ABORT
        assert result["reason"] == "no_infrared_emitters"

    @pytest.mark.usefixtures(
        "mock_infrared_emitter_entity",
        "mock_infrared_receiver_entity",
        "mock_second_infrared_emitter",
    )
    @pytest.mark.parametrize(
        "emitter_entity_id",
        [
            pytest.param(SECOND_EMITTER_ENTITY_ID, id="change_emitter"),
            pytest.param(EMITTER_ENTITY_ID, id="same_emitter"),
        ],
    )
    async def test_reconfigure_flow(
        self,
        hass: HomeAssistant,
        init_integration: MockConfigEntry,
        emitter_entity_id: str,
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
            *self._infrared_input(),
        }
        assert {
            key: get_schema_suggested_value(schema, key)
            for key in self._infrared_input()
        } == self._infrared_input()

        user_input = {
            **self.RECONFIGURE_INPUT,
            **self._infrared_input(emitter_entity_id),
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

    @pytest.mark.usefixtures(
        "mock_infrared_emitter_entity",
        "mock_infrared_receiver_entity",
        "mock_second_infrared_emitter",
    )
    async def test_reconfigure_flow_already_configured(
        self, hass: HomeAssistant, mock_config_entry: MockConfigEntry
    ) -> None:
        """Test reconfigure aborts when another entry uses the chosen emitter."""
        mock_config_entry.add_to_hass(hass)
        original_data = dict(mock_config_entry.data)
        infrared_keys = self._infrared_input().keys()
        MockConfigEntry(
            domain=self.DOMAIN,
            data={
                **{
                    key: value
                    for key, value in original_data.items()
                    if key not in infrared_keys
                },
                **self.RECONFIGURE_INPUT,
                self.EMITTER_KEY: SECOND_EMITTER_ENTITY_ID,
            },
        ).add_to_hass(hass)

        result = await mock_config_entry.start_reconfigure_flow(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                **self.RECONFIGURE_INPUT,
                **self._infrared_input(SECOND_EMITTER_ENTITY_ID),
            },
        )

        assert result["type"] is FlowResultType.ABORT
        assert result["reason"] == "already_configured"
        assert mock_config_entry.data == original_data

    @pytest.mark.usefixtures("mock_infrared_receiver_entity")
    async def test_reconfigure_flow_no_emitters(
        self, hass: HomeAssistant, mock_config_entry: MockConfigEntry
    ) -> None:
        """Test reconfigure aborts when there are no infrared emitters."""
        mock_config_entry.add_to_hass(hass)

        result = await mock_config_entry.start_reconfigure_flow(hass)

        assert result["type"] is FlowResultType.ABORT
        assert result["reason"] == "no_infrared_emitters"


class InfraredReceiverConsumerConfigFlowTests(InfraredConsumerConfigFlowTests):
    """Tests for an InfraredConsumerConfigFlow that also selects a receiver.

    The integration's `mock_config_entry` must also use `RECEIVER_ENTITY_ID`.
    """

    RECEIVER_KEY: ClassVar[str]

    @override
    def _infrared_input(
        self, emitter_entity_id: str = EMITTER_ENTITY_ID
    ) -> dict[str, str]:
        """Return the input that selects the infrared entities."""
        return {
            **super()._infrared_input(emitter_entity_id),
            self.RECEIVER_KEY: RECEIVER_ENTITY_ID,
        }

    @pytest.fixture
    async def mock_second_infrared_receiver(
        self, hass: HomeAssistant, init_infrared: None
    ) -> None:
        """Add a second infrared receiver to choose from."""
        await hass.data[DATA_COMPONENT].async_add_entities(
            [MockInfraredReceiverEntity("second_ir_receiver", "Second IR receiver")]
        )

    @pytest.mark.usefixtures("mock_infrared_emitter_entity")
    async def test_user_flow_without_receiver(self, hass: HomeAssistant) -> None:
        """Test the user flow creates an entry without a receiver."""
        result = await hass.config_entries.flow.async_init(
            self.DOMAIN, context={"source": SOURCE_USER}
        )
        user_input = {**self.USER_INPUT, self.EMITTER_KEY: EMITTER_ENTITY_ID}
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input
        )

        assert result["type"] is FlowResultType.CREATE_ENTRY
        assert result["data"] == user_input

    @pytest.mark.usefixtures(
        "mock_infrared_emitter_entity",
        "mock_infrared_receiver_entity",
        "mock_second_infrared_emitter",
    )
    async def test_user_flow_receiver_already_configured(
        self, hass: HomeAssistant, mock_config_entry: MockConfigEntry
    ) -> None:
        """Test the user flow aborts when an entry already uses the receiver."""
        mock_config_entry.add_to_hass(hass)

        result = await hass.config_entries.flow.async_init(
            self.DOMAIN, context={"source": SOURCE_USER}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {**self.USER_INPUT, **self._infrared_input(SECOND_EMITTER_ENTITY_ID)},
        )

        assert result["type"] is FlowResultType.ABORT
        assert result["reason"] == "already_configured"

    @pytest.mark.usefixtures(
        "mock_infrared_emitter_entity", "mock_infrared_receiver_entity"
    )
    async def test_reconfigure_flow_add_receiver(
        self, hass: HomeAssistant, mock_config_entry: MockConfigEntry
    ) -> None:
        """Test reconfiguring adds a receiver to an entry without one."""
        mock_config_entry.add_to_hass(hass)
        hass.config_entries.async_update_entry(
            mock_config_entry,
            data={
                key: value
                for key, value in mock_config_entry.data.items()
                if key != self.RECEIVER_KEY
            },
        )

        result = await mock_config_entry.start_reconfigure_flow(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {**self.RECONFIGURE_INPUT, **self._infrared_input()}
        )
        await hass.async_block_till_done()

        assert result["type"] is FlowResultType.ABORT
        assert result["reason"] == "reconfigure_successful"
        assert mock_config_entry.data[self.RECEIVER_KEY] == RECEIVER_ENTITY_ID

    @pytest.mark.usefixtures(
        "mock_infrared_emitter_entity", "mock_infrared_receiver_entity"
    )
    async def test_reconfigure_flow_remove_receiver(
        self, hass: HomeAssistant, init_integration: MockConfigEntry
    ) -> None:
        """Test reconfiguring without a receiver removes it from the entry."""
        result = await init_integration.start_reconfigure_flow(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {**self.RECONFIGURE_INPUT, self.EMITTER_KEY: EMITTER_ENTITY_ID},
        )
        await hass.async_block_till_done()

        assert result["type"] is FlowResultType.ABORT
        assert result["reason"] == "reconfigure_successful"
        assert self.RECEIVER_KEY not in init_integration.data
        assert init_integration.state is ConfigEntryState.LOADED

    @pytest.mark.usefixtures(
        "mock_infrared_emitter_entity",
        "mock_infrared_receiver_entity",
        "mock_second_infrared_emitter",
        "mock_second_infrared_receiver",
    )
    async def test_reconfigure_flow_receiver_already_configured(
        self, hass: HomeAssistant, mock_config_entry: MockConfigEntry
    ) -> None:
        """Test reconfigure aborts when another entry uses the chosen receiver."""
        mock_config_entry.add_to_hass(hass)
        original_data = dict(mock_config_entry.data)
        MockConfigEntry(
            domain=self.DOMAIN,
            data={
                **original_data,
                **self.RECONFIGURE_INPUT,
                self.EMITTER_KEY: SECOND_EMITTER_ENTITY_ID,
                self.RECEIVER_KEY: SECOND_RECEIVER_ENTITY_ID,
            },
        ).add_to_hass(hass)

        result = await mock_config_entry.start_reconfigure_flow(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                **self.RECONFIGURE_INPUT,
                self.EMITTER_KEY: EMITTER_ENTITY_ID,
                self.RECEIVER_KEY: SECOND_RECEIVER_ENTITY_ID,
            },
        )

        assert result["type"] is FlowResultType.ABORT
        assert result["reason"] == "already_configured"
        assert mock_config_entry.data == original_data
