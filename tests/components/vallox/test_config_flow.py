"""Test the Vallox integration config flow."""

from unittest.mock import AsyncMock

import pytest
from pytest_homeassistant.common import MockConfigEntry
from vallox_websocket_api import ValloxApiException, ValloxWebsocketException

from homeassistant.components.vallox.const import DOMAIN
from homeassistant.config_entries import SOURCE_USER
from homeassistant.const import CONF_HOST, CONF_NAME
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr

from . import OTHER_UUID, TEST_HOST, TEST_NAME, TEST_UUID

OTHER_HOST = "192.168.100.60"
INVALID_HOST = "test.host.com"


@pytest.mark.usefixtures("mock_vallox_client")
async def test_form_create_entry(
    hass: HomeAssistant, mock_setup_entry: AsyncMock
) -> None:
    """Test that an entry is created with valid input."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] is None

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: TEST_HOST}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == TEST_NAME
    assert result["data"] == {CONF_HOST: TEST_HOST, CONF_NAME: TEST_NAME}
    assert result["result"].unique_id == TEST_UUID
    assert len(mock_setup_entry.mock_calls) == 1


@pytest.mark.usefixtures("mock_vallox_client", "mock_setup_entry")
async def test_form_invalid_host(hass: HomeAssistant) -> None:
    """Test that an invalid host is rejected and the flow recovers."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: INVALID_HOST}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_HOST: "invalid_host"}

    # Verify recovery without starting a new flow (rule config-flow-test-coverage).
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: TEST_HOST}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {CONF_HOST: TEST_HOST, CONF_NAME: TEST_NAME}
    assert result["result"].unique_id == TEST_UUID


@pytest.mark.usefixtures("mock_setup_entry")
@pytest.mark.parametrize(
    ("exception", "error"),
    [
        pytest.param(ValloxApiException, "cannot_connect", id="api_error"),
        pytest.param(ValloxWebsocketException, "cannot_connect", id="websocket_error"),
        pytest.param(Exception, "unknown", id="unknown_error"),
    ],
)
async def test_form_errors(
    hass: HomeAssistant,
    mock_vallox_client: AsyncMock,
    exception: type[Exception],
    error: str,
) -> None:
    """Test that connection errors are handled and the flow recovers."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    mock_vallox_client.fetch_metric_data.side_effect = exception
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: TEST_HOST}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_HOST: error}

    # Verify recovery without starting a new flow (rule config-flow-test-coverage).
    mock_vallox_client.fetch_metric_data.side_effect = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: TEST_HOST}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {CONF_HOST: TEST_HOST, CONF_NAME: TEST_NAME}
    assert result["result"].unique_id == TEST_UUID


@pytest.mark.usefixtures("mock_vallox_client")
@pytest.mark.parametrize(
    "host",
    [
        pytest.param(TEST_HOST, id="same_host"),
        pytest.param(OTHER_HOST, id="same_unit_at_new_host"),
    ],
)
async def test_form_already_configured(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, host: str
) -> None:
    """Test that a unit that is already configured is rejected."""
    mock_config_entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: host}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.usefixtures("mock_vallox_client", "mock_setup_entry")
@pytest.mark.parametrize(
    "host",
    [
        pytest.param(OTHER_HOST, id="new_host"),
        # Resubmitting the current host is expected to succeed as well.
        pytest.param(TEST_HOST, id="unchanged_host"),
    ],
)
async def test_reconfigure_host(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, host: str
) -> None:
    """Test that the host can be reconfigured."""
    mock_config_entry.add_to_hass(hass)

    result = await mock_config_entry.start_reconfigure_flow(hass)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: host}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert mock_config_entry.data[CONF_HOST] == host


@pytest.mark.usefixtures("mock_vallox_client", "mock_setup_entry")
async def test_reconfigure_entry_without_unique_id(
    hass: HomeAssistant, device_registry: dr.DeviceRegistry
) -> None:
    """Test that reconfiguring adds a missing unique ID to a config entry.

    The migration cannot give every old entry a unique ID.
    """
    entry = MockConfigEntry(
        domain=DOMAIN,
        minor_version=2,
        data={CONF_HOST: TEST_HOST, CONF_NAME: TEST_NAME},
    )
    entry.add_to_hass(hass)
    for uuid in (OTHER_UUID, TEST_UUID):
        device_registry.async_get_or_create(
            config_entry_id=entry.entry_id, identifiers={(DOMAIN, uuid)}
        )

    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: OTHER_HOST}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data[CONF_HOST] == OTHER_HOST
    assert entry.unique_id == TEST_UUID


@pytest.mark.usefixtures("mock_vallox_client", "mock_setup_entry")
@pytest.mark.parametrize(
    "device_uuids",
    [
        pytest.param(
            [OTHER_UUID, "00640006-0007-0008-0009-000a000b000c"], id="other_devices"
        ),
        pytest.param([], id="no_device"),
    ],
)
async def test_reconfigure_entry_without_unique_id_to_unknown_unit_fails(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    device_uuids: list[str],
) -> None:
    """Test that an entry without a unique ID only accepts a unit it already has."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        minor_version=2,
        data={CONF_HOST: TEST_HOST, CONF_NAME: TEST_NAME},
    )
    entry.add_to_hass(hass)
    for uuid in device_uuids:
        device_registry.async_get_or_create(
            config_entry_id=entry.entry_id, identifiers={(DOMAIN, uuid)}
        )

    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: OTHER_HOST}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "unique_id_mismatch"
    assert entry.data[CONF_HOST] == TEST_HOST
    assert entry.unique_id is None


@pytest.mark.usefixtures("mock_vallox_client", "mock_setup_entry")
async def test_reconfigure_to_unit_of_another_entry_fails(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test that an entry without a unique ID cannot take over a configured unit."""
    mock_config_entry.add_to_hass(hass)
    entry = MockConfigEntry(
        domain=DOMAIN,
        minor_version=2,
        data={CONF_HOST: "192.168.100.70", CONF_NAME: "Vallox 2"},
    )
    entry.add_to_hass(hass)
    device_registry.async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={(DOMAIN, TEST_UUID)}
    )

    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: OTHER_HOST}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.data[CONF_HOST] == "192.168.100.70"
    assert entry.unique_id is None


@pytest.mark.usefixtures("mock_vallox_client", "mock_setup_entry")
@pytest.mark.parametrize("metrics", [{"A_CYC_UUID0": 99}])
async def test_reconfigure_to_different_unit_fails(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test that changing the host to the host of a different unit fails."""
    mock_config_entry.add_to_hass(hass)

    result = await mock_config_entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: OTHER_HOST}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "unique_id_mismatch"
    assert mock_config_entry.data[CONF_HOST] == TEST_HOST


@pytest.mark.usefixtures("mock_vallox_client", "mock_setup_entry")
@pytest.mark.parametrize("metrics", [{"A_CYC_UUID0": 99}])
async def test_reconfigure_migrated_entry_to_different_unit_fails(
    hass: HomeAssistant, device_registry: dr.DeviceRegistry
) -> None:
    """Test that an entry that was created without a unique ID keeps its unit."""
    entry = MockConfigEntry(
        domain=DOMAIN, data={CONF_HOST: TEST_HOST, CONF_NAME: TEST_NAME}
    )
    entry.add_to_hass(hass)
    device_registry.async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={(DOMAIN, TEST_UUID)}
    )
    await hass.config_entries.async_setup(entry.entry_id)

    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: OTHER_HOST}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "unique_id_mismatch"
    assert entry.data[CONF_HOST] == TEST_HOST
    assert entry.unique_id == TEST_UUID


@pytest.mark.usefixtures("mock_vallox_client", "mock_setup_entry")
async def test_reconfigure_host_to_same_host_as_another_fails(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test that changing the host to the host of another entry fails."""
    mock_config_entry.add_to_hass(hass)
    MockConfigEntry(
        domain=DOMAIN,
        data={CONF_HOST: OTHER_HOST, CONF_NAME: "Vallox 2"},
    ).add_to_hass(hass)

    result = await mock_config_entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: OTHER_HOST}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert mock_config_entry.data[CONF_HOST] == TEST_HOST


@pytest.mark.usefixtures("mock_vallox_client", "mock_setup_entry")
async def test_reconfigure_invalid_host(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test that an invalid host is rejected and the reconfigure flow recovers."""
    mock_config_entry.add_to_hass(hass)

    result = await mock_config_entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: INVALID_HOST}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_HOST: "invalid_host"}
    assert mock_config_entry.data[CONF_HOST] == TEST_HOST

    # Verify recovery without starting a new flow (rule config-flow-test-coverage).
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: OTHER_HOST}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert mock_config_entry.data[CONF_HOST] == OTHER_HOST


@pytest.mark.usefixtures("mock_setup_entry")
@pytest.mark.parametrize(
    ("exception", "error"),
    [
        pytest.param(ValloxApiException, "cannot_connect", id="api_error"),
        pytest.param(Exception, "unknown", id="unknown_error"),
    ],
)
async def test_reconfigure_errors(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_vallox_client: AsyncMock,
    exception: type[Exception],
    error: str,
) -> None:
    """Test that connection errors are handled and the reconfigure flow recovers."""
    mock_config_entry.add_to_hass(hass)

    result = await mock_config_entry.start_reconfigure_flow(hass)

    mock_vallox_client.fetch_metric_data.side_effect = exception
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: OTHER_HOST}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_HOST: error}
    assert mock_config_entry.data[CONF_HOST] == TEST_HOST

    # Verify recovery without starting a new flow (rule config-flow-test-coverage).
    mock_vallox_client.fetch_metric_data.side_effect = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: OTHER_HOST}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert mock_config_entry.data[CONF_HOST] == OTHER_HOST
