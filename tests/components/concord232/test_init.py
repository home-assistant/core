"""Tests for the Concord232 integration setup."""

import threading
from unittest.mock import MagicMock

import pytest
from pytest_homeassistant.common import MockConfigEntry
import requests

from homeassistant.components.concord232 import DATA_CONNECT_JOBS
from homeassistant.components.concord232.const import DEFAULT_PORT, DOMAIN
from homeassistant.config_entries import SOURCE_IMPORT, ConfigEntryState
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant

from .conftest import setup_integration


@pytest.mark.usefixtures("mock_concord232_client")
async def test_load_unload_entry(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test the entry loads both platforms and unloads cleanly."""
    await setup_integration(hass, mock_config_entry)
    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert hass.states.get("alarm_control_panel.localhost") is not None
    assert hass.states.get("binary_sensor.front_door") is not None

    await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED
    assert hass.states.get("alarm_control_panel.localhost") is None
    assert hass.states.get("binary_sensor.front_door") is None


async def test_platforms_share_one_client(
    hass: HomeAssistant,
    mock_concord232_client_class: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the entry creates a single client for both platforms."""
    await setup_integration(hass, mock_config_entry)

    assert mock_concord232_client_class.call_count == 1


@pytest.mark.parametrize(
    "error",
    [
        pytest.param(requests.exceptions.ConnectionError("boom"), id="connection"),
        pytest.param(requests.exceptions.Timeout("slow"), id="timeout"),
    ],
)
async def test_setup_connection_error_retries(
    hass: HomeAssistant,
    mock_concord232_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    error: requests.exceptions.RequestException,
) -> None:
    """Test an unreachable server defers setup instead of creating entities."""
    mock_concord232_client.list_zones.side_effect = error
    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    assert hass.states.get("alarm_control_panel.localhost") is None
    assert hass.states.get("binary_sensor.front_door") is None


async def test_setup_retries_when_server_does_not_answer(
    hass: HomeAssistant,
    hanging_server: threading.Event,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a server that accepts the request and never answers defers setup."""
    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    assert not hass.states.async_entity_ids()

    hanging_server.set()
    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_config_entry.state is ConfigEntryState.LOADED


async def test_setup_retries_share_one_executor_job(
    hass: HomeAssistant,
    hanging_server: threading.Event,
    mock_concord232_client_class: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test setup retries do not each block a thread on a hanging server."""
    await setup_integration(hass, mock_config_entry)
    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY

    for _ in range(3):
        await hass.config_entries.async_reload(mock_config_entry.entry_id)
        await hass.async_block_till_done()
        assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY

    # Every job creates its own client: the retries waited for the first job
    assert mock_concord232_client_class.call_count == 1
    assert len(hass.data[DATA_CONNECT_JOBS]) == 1

    # The job is released once the server answers and the next retry connects
    job = hass.data[DATA_CONNECT_JOBS]["localhost", DEFAULT_PORT]
    hanging_server.set()
    await job
    await hass.async_block_till_done()
    assert not hass.data[DATA_CONNECT_JOBS]

    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert mock_concord232_client_class.call_count == 2
    assert not hass.data[DATA_CONNECT_JOBS]


async def test_alarm_only_entry_does_not_load_zones(
    hass: HomeAssistant, mock_concord232_client: MagicMock
) -> None:
    """Test an entry without zone sensors only uses the partitions endpoint."""
    mock_concord232_client.list_zones.side_effect = KeyError("zones")
    entry = MockConfigEntry(
        domain=DOMAIN,
        source=SOURCE_IMPORT,
        title="localhost",
        data={
            CONF_HOST: "localhost",
            CONF_PORT: DEFAULT_PORT,
            "platforms": ["alarm_control_panel"],
        },
    )
    await setup_integration(hass, entry)

    assert entry.state is ConfigEntryState.LOADED
    mock_concord232_client.list_zones.assert_not_called()

    # It still waits for a server that does not answer
    mock_concord232_client.list_partitions.side_effect = (
        requests.exceptions.ConnectionError("boom")
    )
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_RETRY


@pytest.mark.parametrize(
    "error",
    [
        pytest.param(KeyError("zones"), id="json_without_zones"),
        pytest.param(TypeError("list indices"), id="json_not_an_object"),
    ],
)
async def test_setup_foreign_server_retries(
    hass: HomeAssistant,
    mock_concord232_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    error: Exception,
) -> None:
    """Test a host that does not answer like concord232 defers setup."""
    mock_concord232_client.list_zones.side_effect = error
    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY


@pytest.mark.usefixtures("mock_concord232_client")
@pytest.mark.parametrize(
    ("platforms", "alarm_expected", "sensor_expected"),
    [
        (["alarm_control_panel"], True, False),
        (["binary_sensor"], False, True),
        (["alarm_control_panel", "binary_sensor"], True, True),
    ],
)
async def test_imported_entry_loads_only_its_yaml_platforms(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    platforms: list[str],
    alarm_expected: bool,
    sensor_expected: bool,
) -> None:
    """Test an imported entry sets up and unloads the platforms it stores."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        source=SOURCE_IMPORT,
        title="localhost",
        data={CONF_HOST: "localhost", CONF_PORT: DEFAULT_PORT, "platforms": platforms},
    )
    await setup_integration(hass, entry)

    assert bool(hass.states.async_entity_ids("alarm_control_panel")) is alarm_expected
    assert bool(hass.states.async_entity_ids("binary_sensor")) is sensor_expected

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.NOT_LOADED
    assert not hass.states.async_entity_ids("alarm_control_panel")
    assert not hass.states.async_entity_ids("binary_sensor")
    assert "Ignored unload request" not in caplog.text
