"""Tests for the radio frequency config flow helpers."""

from collections.abc import Generator
from typing import Any
from unittest.mock import AsyncMock

import probatio
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    MockModule,
    mock_config_flow,
    mock_integration,
    mock_platform,
)
from pytest_homeassistant.components.radio_frequency import (
    ENTITY_ID,
    RECEIVER_ENTITY_ID,
)
from pytest_homeassistant.components.radio_frequency.common import (
    MockRadioFrequencyCommand,
    MockRadioFrequencyEntity,
)
from rf_protocols import RadioFrequencyCommand

from homeassistant.components.radio_frequency import (
    DATA_COMPONENT,
    RadioFrequencyConsumerConfigFlow,
)
from homeassistant.config_entries import SOURCE_USER, ConfigFlowResult
from homeassistant.core import HomeAssistant, callback
from homeassistant.data_entry_flow import FlowResultType, InvalidData
from homeassistant.helpers import entity_registry as er

TEST_DOMAIN = "test"
CONF_DEVICE_TYPE = "device_type"
TRANSMITTER_KEY = "transmitter_entity_id"
INCOMPATIBLE_ENTITY_ID = "radio_frequency.incompatible_rf_transmitter"
OTHER_ENTITY_ID = "radio_frequency.other_rf_transmitter"


class MockRadioFrequencyConsumerFlow(RadioFrequencyConsumerConfigFlow):
    """Config flow that uses the default radio frequency steps."""

    RF_TRANSMITTER_KEY = TRANSMITTER_KEY

    async def _async_rf_sample_command(self) -> RadioFrequencyCommand:
        """Return a command of the device."""
        return MockRadioFrequencyCommand()

    async def _async_rf_entry_title(self, user_input: dict[str, Any]) -> str:
        """Return the title of a new entry."""
        return "Test device"


class MockDeviceTypeConsumerFlow(MockRadioFrequencyConsumerFlow):
    """Config flow with an option to pick a device type in addition to the default ones."""

    @callback
    def _async_rf_schema(self, transmitters: list[str]) -> probatio.Schema:
        """Return the device type and transmitter schema."""
        return probatio.Schema(
            {
                probatio.Required(CONF_DEVICE_TYPE): str,
                **self._async_rf_entity_fields(transmitters),
            }
        )

    @callback
    def _async_rf_match_dict(self, user_input: dict[str, Any]) -> dict[str, Any]:
        """Return the device type."""
        return {CONF_DEVICE_TYPE: user_input[CONF_DEVICE_TYPE]}


@pytest.fixture
def consumer_flow() -> type[RadioFrequencyConsumerConfigFlow]:
    """Return the mock consumer config flow class to register."""
    return MockRadioFrequencyConsumerFlow


@pytest.fixture(autouse=True)
def mock_consumer_flow(
    hass: HomeAssistant, consumer_flow: type[RadioFrequencyConsumerConfigFlow]
) -> Generator[None]:
    """Register the mock consumer config flow."""
    mock_integration(
        hass, MockModule(TEST_DOMAIN, async_setup_entry=AsyncMock(return_value=None))
    )
    mock_platform(hass, f"{TEST_DOMAIN}.config_flow", None)
    with mock_config_flow(TEST_DOMAIN, consumer_flow):
        yield


@pytest.fixture
def ignore_translations_for_mock_domains() -> list[str]:
    """Do not validate translations for the mock consumer integration."""
    return [TEST_DOMAIN]


@pytest.fixture
async def mock_incompatible_rf_transmitter(
    hass: HomeAssistant, init_radio_frequency: None
) -> None:
    """Add a transmitter that cannot send the device commands."""
    await hass.data[DATA_COMPONENT].async_add_entities(
        [
            MockRadioFrequencyEntity(
                "incompatible_rf_transmitter", [], name="Incompatible RF transmitter"
            )
        ]
    )


async def _async_run_flow(
    hass: HomeAssistant, user_input: dict[str, Any]
) -> ConfigFlowResult:
    """Start the mock consumer flow and submit the user step."""
    result = await hass.config_entries.flow.async_init(
        TEST_DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    return await hass.config_entries.flow.async_configure(result["flow_id"], user_input)


@pytest.mark.usefixtures("init_radio_frequency")
async def test_abort_no_transmitters(hass: HomeAssistant) -> None:
    """Test the user flow aborts when there are no transmitters."""
    result = await hass.config_entries.flow.async_init(
        TEST_DOMAIN, context={"source": SOURCE_USER}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_transmitters"


@pytest.mark.usefixtures("mock_incompatible_rf_transmitter")
async def test_abort_no_compatible_transmitters(hass: HomeAssistant) -> None:
    """Test the user flow aborts when no transmitter can send the commands."""
    result = await hass.config_entries.flow.async_init(
        TEST_DOMAIN, context={"source": SOURCE_USER}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_compatible_transmitters"
    assert result["description_placeholders"] == {
        "frequency": "433.92 MHz",
        "modulation": "OOK",
    }


@pytest.mark.usefixtures("mock_rf_entity")
async def test_create_entry(hass: HomeAssistant) -> None:
    """Test creating an entry with the selected transmitter."""
    result = await _async_run_flow(hass, {TRANSMITTER_KEY: ENTITY_ID})

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Test device"
    assert result["data"] == {TRANSMITTER_KEY: ENTITY_ID}


@pytest.mark.parametrize(
    "user_input",
    [
        pytest.param({}, id="no_transmitter"),
        pytest.param({TRANSMITTER_KEY: RECEIVER_ENTITY_ID}, id="receiver"),
        pytest.param(
            {TRANSMITTER_KEY: INCOMPATIBLE_ENTITY_ID}, id="incompatible_transmitter"
        ),
    ],
)
@pytest.mark.usefixtures(
    "mock_rf_entity", "mock_rf_receiver_entity", "mock_incompatible_rf_transmitter"
)
async def test_invalid_transmitter_selection(
    hass: HomeAssistant, user_input: dict[str, str]
) -> None:
    """Test the transmitter is required and must be able to send the commands."""
    assert hass.states.get(INCOMPATIBLE_ENTITY_ID) is not None

    with pytest.raises(InvalidData):
        await _async_run_flow(hass, user_input)


@pytest.mark.usefixtures("mock_rf_entity")
async def test_transmitter_renamed_before_submit(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test the user form is shown again if the transmitter was renamed meanwhile."""
    result = await hass.config_entries.flow.async_init(
        TEST_DOMAIN, context={"source": SOURCE_USER}
    )
    entity_registry.async_update_entity(ENTITY_ID, new_entity_id=OTHER_ENTITY_ID)
    await hass.async_block_till_done()

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {TRANSMITTER_KEY: ENTITY_ID}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {TRANSMITTER_KEY: OTHER_ENTITY_ID}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {TRANSMITTER_KEY: OTHER_ENTITY_ID}


@pytest.mark.usefixtures("mock_rf_entity")
async def test_reconfigure_transmitter_renamed_before_submit(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test the reconfigure form is shown again if the transmitter was renamed."""
    original_data = {TRANSMITTER_KEY: "radio_frequency.old_rf_transmitter"}
    entry = MockConfigEntry(domain=TEST_DOMAIN, data=original_data)
    entry.add_to_hass(hass)

    result = await entry.start_reconfigure_flow(hass)
    entity_registry.async_update_entity(ENTITY_ID, new_entity_id=OTHER_ENTITY_ID)
    await hass.async_block_till_done()

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {TRANSMITTER_KEY: ENTITY_ID}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    assert entry.data == original_data

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {TRANSMITTER_KEY: OTHER_ENTITY_ID}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data == {TRANSMITTER_KEY: OTHER_ENTITY_ID}


@pytest.mark.parametrize("consumer_flow", [MockDeviceTypeConsumerFlow])
@pytest.mark.parametrize(
    ("entry_device_type", "expected_type", "expected_reason"),
    [
        pytest.param(
            "tv", FlowResultType.ABORT, "already_configured", id="same_match_data"
        ),
        pytest.param("ac", FlowResultType.CREATE_ENTRY, None, id="other_match_data"),
    ],
)
@pytest.mark.usefixtures("mock_rf_entity")
async def test_transmitter_match(
    hass: HomeAssistant,
    entry_device_type: str,
    expected_type: FlowResultType,
    expected_reason: str | None,
) -> None:
    """Test a transmitter in use only aborts with the same match data."""
    MockConfigEntry(
        domain=TEST_DOMAIN,
        data={CONF_DEVICE_TYPE: entry_device_type, TRANSMITTER_KEY: ENTITY_ID},
    ).add_to_hass(hass)

    result = await _async_run_flow(
        hass, {CONF_DEVICE_TYPE: "tv", TRANSMITTER_KEY: ENTITY_ID}
    )

    assert result["type"] is expected_type
    assert result.get("reason") == expected_reason


@pytest.mark.parametrize("consumer_flow", [MockDeviceTypeConsumerFlow])
@pytest.mark.usefixtures("mock_rf_entity")
async def test_reconfigure(hass: HomeAssistant) -> None:
    """Test reconfiguring only shows the transmitter and keeps the other data."""
    entry = MockConfigEntry(
        domain=TEST_DOMAIN,
        data={CONF_DEVICE_TYPE: "tv", TRANSMITTER_KEY: OTHER_ENTITY_ID},
    )
    entry.add_to_hass(hass)

    result = await entry.start_reconfigure_flow(hass)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    assert [str(key) for key in result["data_schema"].schema] == [TRANSMITTER_KEY]

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {TRANSMITTER_KEY: ENTITY_ID}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data == {CONF_DEVICE_TYPE: "tv", TRANSMITTER_KEY: ENTITY_ID}


@pytest.mark.parametrize("consumer_flow", [MockDeviceTypeConsumerFlow])
@pytest.mark.parametrize(
    ("other_device_type", "expected_reason", "expected_transmitter"),
    [
        pytest.param("tv", "already_configured", OTHER_ENTITY_ID, id="same_match_data"),
        pytest.param("ac", "reconfigure_successful", ENTITY_ID, id="other_match_data"),
    ],
)
@pytest.mark.usefixtures("mock_rf_entity")
async def test_reconfigure_transmitter_match(
    hass: HomeAssistant,
    other_device_type: str,
    expected_reason: str,
    expected_transmitter: str,
) -> None:
    """Test reconfiguring only aborts when another entry has the same match data."""
    entry = MockConfigEntry(
        domain=TEST_DOMAIN,
        data={CONF_DEVICE_TYPE: "tv", TRANSMITTER_KEY: OTHER_ENTITY_ID},
    )
    entry.add_to_hass(hass)
    MockConfigEntry(
        domain=TEST_DOMAIN,
        data={CONF_DEVICE_TYPE: other_device_type, TRANSMITTER_KEY: ENTITY_ID},
    ).add_to_hass(hass)

    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {TRANSMITTER_KEY: ENTITY_ID}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == expected_reason
    assert entry.data[TRANSMITTER_KEY] == expected_transmitter


@pytest.mark.parametrize(
    ("transmitters", "expected_reason"),
    [
        pytest.param([], "no_transmitters", id="no_transmitters"),
        pytest.param(
            [MockRadioFrequencyEntity("incompatible_rf_transmitter", [])],
            "no_compatible_transmitters",
            id="no_compatible_transmitters",
        ),
    ],
)
@pytest.mark.usefixtures("init_radio_frequency")
async def test_reconfigure_abort_no_transmitters(
    hass: HomeAssistant,
    transmitters: list[MockRadioFrequencyEntity],
    expected_reason: str,
) -> None:
    """Test the reconfigure flow aborts when no transmitter can send the commands."""
    await hass.data[DATA_COMPONENT].async_add_entities(transmitters)
    entry = MockConfigEntry(domain=TEST_DOMAIN, data={TRANSMITTER_KEY: ENTITY_ID})
    entry.add_to_hass(hass)

    result = await entry.start_reconfigure_flow(hass)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == expected_reason
