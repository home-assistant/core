"""Common fixtures for the mill tests."""

from collections.abc import Generator
from unittest.mock import AsyncMock, MagicMock, patch

from mill import Heater
from mill_local import DisplayUnit, PredictiveHeatingType
import pytest
from pytest_homeassistant.common import MockConfigEntry, load_json_object_fixture

from homeassistant.components.mill.const import CLOUD, CONNECTION_TYPE, DOMAIN, LOCAL
from homeassistant.const import CONF_IP_ADDRESS, CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant

from . import (
    CLOUD_HEATER_ID,
    CLOUD_HEATER_NAME,
    LOCAL_IP_ADDRESS,
    LOCAL_MAC_ADDRESS,
    PASSWORD,
    USERNAME,
    setup_integration,
)


@pytest.fixture
def mock_setup_entry() -> Generator[AsyncMock]:
    """Override async_setup_entry."""
    with patch(
        "homeassistant.components.mill.async_setup_entry", return_value=None
    ) as mock_setup_entry:
        yield mock_setup_entry


@pytest.fixture
def mock_mill_client() -> Generator[MagicMock]:
    """Mock the Mill cloud client."""
    with (
        patch("homeassistant.components.mill.Mill", autospec=True) as mock_client,
        patch("homeassistant.components.mill.config_flow.Mill", new=mock_client),
    ):
        client = mock_client.return_value
        heater = Heater(
            name=CLOUD_HEATER_NAME,
            device_id=CLOUD_HEATER_ID,
            available=True,
            is_heating=False,
            power_status=False,
            current_temp=20.0,
            set_temp=20.0,
        )
        heater.data = {"deviceSettings": {"reported": {"max_heater_power": 700}}}
        client.devices = {CLOUD_HEATER_ID: heater}
        client.connect.return_value = True
        client.fetch_heater_and_sensor_data.return_value = client.devices
        client.fetch_historic_energy_usage.return_value = {}
        yield client


@pytest.fixture
def local_model() -> str:
    """Return the model reported by the local API."""
    return "Mill HeaterGen3Panel"


@pytest.fixture
def mock_mill_local_client(local_model: str) -> Generator[MagicMock]:
    """Mock the Mill local client."""
    with (
        patch("homeassistant.components.mill.MillLocal", autospec=True) as mock_client,
        patch("homeassistant.components.mill.config_flow.MillLocal", new=mock_client),
    ):
        client = mock_client.return_value
        client.name = local_model
        client.device_ip = LOCAL_IP_ADDRESS
        client.mac_address = LOCAL_MAC_ADDRESS
        client.url = f"http://{LOCAL_IP_ADDRESS}"
        client.version = "0x261023"
        client.connect.return_value = {
            "name": local_model,
            "mac_address": LOCAL_MAC_ADDRESS,
            "version": client.version,
            "operation_key": "",
            "status": "ok",
        }
        client.fetch_heater_and_sensor_data.return_value = load_json_object_fixture(
            "local_status.json", DOMAIN
        )
        client.fetch_limited_heating_power.return_value = 65
        client.fetch_predictive_heating_type.return_value = PredictiveHeatingType.SIMPLE
        client.fetch_display_unit.return_value = DisplayUnit.CELSIUS
        yield client


@pytest.fixture
def connection_type() -> str:
    """Return the connection type of the config entry.

    Parametrize this fixture to set up a cloud or a local entry.
    """
    return LOCAL


@pytest.fixture
def mock_config_entry(connection_type: str) -> MockConfigEntry:
    """Return a Mill config entry for the selected connection type."""
    if connection_type == CLOUD:
        return MockConfigEntry(
            domain=DOMAIN,
            title=USERNAME,
            unique_id=USERNAME,
            data={
                CONNECTION_TYPE: CLOUD,
                CONF_USERNAME: USERNAME,
                CONF_PASSWORD: PASSWORD,
            },
            minor_version=2,
        )
    return MockConfigEntry(
        domain=DOMAIN,
        title=LOCAL_IP_ADDRESS,
        unique_id=LOCAL_MAC_ADDRESS,
        data={CONNECTION_TYPE: LOCAL, CONF_IP_ADDRESS: LOCAL_IP_ADDRESS},
        minor_version=2,
    )


@pytest.fixture
async def init_integration(
    hass: HomeAssistant,
    mock_mill_client: MagicMock,
    mock_mill_local_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> MockConfigEntry:
    """Set up the Mill integration with the selected connection type."""
    await setup_integration(hass, mock_config_entry)
    return mock_config_entry
