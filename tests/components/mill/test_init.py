"""Tests for Mill init."""

from unittest.mock import MagicMock

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.mill.const import CLOUD, DOMAIN, LOCAL
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant

from . import PASSWORD, USERNAME, setup_integration

pytestmark = pytest.mark.usefixtures("recorder_mock")


@pytest.fixture
def mock_client(
    connection_type: str,
    mock_mill_client: MagicMock,
    mock_mill_local_client: MagicMock,
) -> MagicMock:
    """Return the client used by the selected connection type."""
    return mock_mill_client if connection_type == CLOUD else mock_mill_local_client


@pytest.mark.parametrize("connection_type", [CLOUD, LOCAL])
async def test_setup_and_unload(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_client: MagicMock,
) -> None:
    """Test setting up and unloading a config entry."""
    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    mock_client.connect.assert_awaited_once()
    mock_client.fetch_heater_and_sensor_data.assert_awaited_once()

    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED


@pytest.mark.parametrize("connection_type", [CLOUD, LOCAL])
@pytest.mark.parametrize(
    ("connect_result", "connect_side_effect"),
    [
        (False, None),
        (None, None),
        (True, TimeoutError),
    ],
)
async def test_setup_connect_fails(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_client: MagicMock,
    connect_result: bool | None,
    connect_side_effect: type[Exception] | None,
) -> None:
    """Test the config entry is retried when the client cannot connect."""
    mock_client.connect.return_value = connect_result
    mock_client.connect.side_effect = connect_side_effect

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY


async def test_setup_with_old_cloud_config(
    hass: HomeAssistant,
    mock_mill_client: MagicMock,
    mock_mill_local_client: MagicMock,
) -> None:
    """Test an entry without connection type is set up as a cloud entry."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_USERNAME: USERNAME, CONF_PASSWORD: PASSWORD},
    )

    await setup_integration(hass, entry)

    assert entry.state is ConfigEntryState.LOADED
    mock_mill_client.connect.assert_awaited_once()
    mock_mill_local_client.connect.assert_not_called()
