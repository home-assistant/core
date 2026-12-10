"""Common fixtures for the mill tests."""

from collections.abc import Generator
from unittest.mock import AsyncMock, patch

from mill import Heater, Sensor, Socket
import pytest
from pytest_homeassistant.common import MockConfigEntry, load_json_object_fixture

from homeassistant.components.mill.const import CLOUD, CONNECTION_TYPE, DOMAIN, LOCAL
from homeassistant.const import CONF_IP_ADDRESS, CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant


@pytest.fixture
def mock_setup_entry() -> Generator[AsyncMock]:
    """Override async_setup_entry."""
    with patch(
        "homeassistant.components.mill.async_setup_entry", return_value=None
    ) as mock_setup_entry:
        yield mock_setup_entry


@pytest.fixture
def mock_local_api() -> Generator[AsyncMock]:
    """Mock a local panel heater."""
    with patch("homeassistant.components.mill.MillLocal", autospec=True) as mock:
        client = mock.return_value
        client.name = "Mill HeaterGen3Panel"
        client.mac_address = "aa:bb:cc:dd:ee:ff"
        client.url = "http://192.0.2.1"
        client.version = "0x261023"
        client.connect.return_value = True
        client.fetch_heater_and_sensor_data.return_value = load_json_object_fixture(
            "local_status.json", "mill"
        )
        client.fetch_limited_heating_power.return_value = 65
        yield client


@pytest.fixture
def mock_local_entry() -> MockConfigEntry:
    """Return a local Mill entry."""
    return MockConfigEntry(
        domain=DOMAIN,
        unique_id="aa:bb:cc:dd:ee:ff",
        data={CONNECTION_TYPE: LOCAL, CONF_IP_ADDRESS: "192.0.2.1"},
    )


@pytest.fixture
async def setup_local(
    hass: HomeAssistant, mock_local_api: AsyncMock, mock_local_entry: MockConfigEntry
) -> MockConfigEntry:
    """Set up the local entry through Home Assistant."""
    mock_local_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_local_entry.entry_id)
    await hass.async_block_till_done()
    return mock_local_entry


@pytest.fixture
def mock_cloud_api() -> Generator[AsyncMock]:
    """Mock cloud devices without enabling network access."""
    with patch("homeassistant.components.mill.Mill", autospec=True) as mock:
        client = mock.return_value
        heater = Heater(name="Cloud heater", device_id="panel", available=True)
        heater.room_name = "Living room"
        heater.room_avg_temp = 21
        heater.data = {"deviceSettings": {"reported": {"max_heater_power": 700}}}
        client.devices = {
            "panel": heater,
            "socket": Socket(name="Cloud socket", device_id="socket", available=True),
            "sensor": Sensor(name="Cloud sensor", device_id="sensor", available=True),
        }
        client.devices["socket"].data = {
            "deviceSettings": {"reported": {"max_heater_power": 1000}}
        }
        client.connect.return_value = True
        client.fetch_heater_and_sensor_data.return_value = client.devices
        client.fetch_historic_energy_usage.return_value = {}
        yield client


@pytest.fixture
def mock_cloud_entry() -> MockConfigEntry:
    """Return a cloud Mill entry."""
    return MockConfigEntry(
        domain=DOMAIN,
        data={CONNECTION_TYPE: CLOUD, CONF_USERNAME: "user", CONF_PASSWORD: "password"},
    )
