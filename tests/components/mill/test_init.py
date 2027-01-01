"""Tests for Mill init."""

from unittest.mock import MagicMock

from aiohttp import ClientError
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.mill.const import CLOUD, CONNECTION_TYPE, DOMAIN, LOCAL
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_IP_ADDRESS, CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr

from . import LOCAL_IP_ADDRESS, LOCAL_MAC_ADDRESS, PASSWORD, USERNAME, setup_integration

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


async def test_migrate_local_entry(
    hass: HomeAssistant, mock_mill_local_client: MagicMock
) -> None:
    """Test a local entry migrates its unique ID from IP address to MAC address."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=LOCAL_IP_ADDRESS,
        data={CONNECTION_TYPE: LOCAL, CONF_IP_ADDRESS: LOCAL_IP_ADDRESS},
        minor_version=1,
    )

    await setup_integration(hass, entry)

    assert entry.state is ConfigEntryState.LOADED
    assert entry.unique_id == LOCAL_MAC_ADDRESS
    assert entry.minor_version == 2


async def test_migrate_cloud_entry(
    hass: HomeAssistant, mock_mill_client: MagicMock
) -> None:
    """Test a cloud entry keeps its unique ID during migration."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=USERNAME,
        data={
            CONNECTION_TYPE: CLOUD,
            CONF_USERNAME: USERNAME,
            CONF_PASSWORD: PASSWORD,
        },
        minor_version=1,
    )

    await setup_integration(hass, entry)

    assert entry.state is ConfigEntryState.LOADED
    assert entry.unique_id == USERNAME
    assert entry.minor_version == 2


@pytest.mark.parametrize("side_effect", [TimeoutError, ClientError])
async def test_migrate_local_entry_cannot_connect(
    hass: HomeAssistant,
    mock_mill_local_client: MagicMock,
    side_effect: type[Exception],
) -> None:
    """Test the migration is retried when the heater is unreachable."""
    mock_mill_local_client.connect.side_effect = side_effect
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=LOCAL_IP_ADDRESS,
        data={CONNECTION_TYPE: LOCAL, CONF_IP_ADDRESS: LOCAL_IP_ADDRESS},
        minor_version=1,
    )

    await setup_integration(hass, entry)

    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert entry.unique_id == LOCAL_IP_ADDRESS
    assert entry.minor_version == 1


async def test_migrate_local_entry_mac_already_configured(
    hass: HomeAssistant,
    mock_mill_local_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the migration stops when another entry already has the MAC address."""
    mock_config_entry.add_to_hass(hass)
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="192.0.2.10",
        data={CONNECTION_TYPE: LOCAL, CONF_IP_ADDRESS: "192.0.2.10"},
        minor_version=1,
    )

    await setup_integration(hass, entry)

    assert entry.state is ConfigEntryState.MIGRATION_ERROR
    assert entry.unique_id == "192.0.2.10"
    assert entry.minor_version == 1


async def test_migrate_local_entry_registered_mac(
    hass: HomeAssistant,
    mock_mill_local_client: MagicMock,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test the migration uses the MAC address in the device registry."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=LOCAL_IP_ADDRESS,
        data={CONNECTION_TYPE: LOCAL, CONF_IP_ADDRESS: LOCAL_IP_ADDRESS},
        minor_version=1,
    )
    entry.add_to_hass(hass)
    # The heater at the saved IP address has another MAC address now.
    device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, "11:22:33:44:55:66")},
    )

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.unique_id == "11:22:33:44:55:66"
    assert entry.minor_version == 2
