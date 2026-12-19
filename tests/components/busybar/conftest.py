"""BUSY Bar test fixtures."""

from collections.abc import Generator
from unittest.mock import AsyncMock, patch

from busylib import AsyncBusyBar, types
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.core import HomeAssistant

from . import DEVICE_ID, HOST, MAC


@pytest.fixture
def mock_client() -> Generator[AsyncMock]:
    """Provide a client with typed device responses."""
    client = AsyncMock(spec=AsyncBusyBar)
    client.__aenter__.return_value = client
    client.base_url = f"http://{HOST}"
    client.transport.return_value = types.NetworkInterfaceInfo(type="wifi")
    client.access.return_value = types.HttpAccessInfo(mode="enabled")
    client.access_token_mint.return_value = types.AccessToken(
        token="12345678-token",
        short_id="12345678",
        display_id="1234",
        name="Home Assistant",
        created_at=0,
        last_used_at=0,
    )
    client.status_device.return_value = types.StatusDevice(usb_mac=MAC)
    client.status.return_value = types.Status(
        device=types.StatusDevice(serial_number="BUSY123", otp_model="BB.1"),
        firmware=types.StatusFirmware(version="1.0", branch="release"),
        system=types.StatusSystem(boot_time=1767225600),
        power=types.StatusPower(
            state=types.PowerState.CHARGING,
            battery_charge=82,
            battery_voltage=4183,
            battery_current=180,
            usb_voltage=4843,
        ),
    )
    client.wifi_status.return_value = types.StatusResponse(
        state=types.WifiState.CONNECTED,
        ssid="Home",
        channel=6,
        rssi=-48,
        ip_config=types.WifiIpConfig(address="192.168.50.20"),
    )
    module = "homeassistant.components.busybar"
    with (
        patch(f"{module}.config_flow.AsyncBusyBar", return_value=client),
        patch(f"{module}.AsyncBusyBar", return_value=client),
        patch(f"{module}.coordinator.AsyncBusyBar", return_value=client),
    ):
        yield client


@pytest.fixture
def mock_config_entry() -> MockConfigEntry:
    """Provide a paired bar."""
    return MockConfigEntry(
        domain="busybar",
        unique_id=DEVICE_ID,
        title="BUSY Bar",
        data={"host": HOST, "token": "12345678-token"},
    )


@pytest.fixture
async def init_integration(
    hass: HomeAssistant,
    mock_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> MockConfigEntry:
    """Set up the sensor platform with a paired bar."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    return mock_config_entry


@pytest.fixture
def mock_setup_entry() -> Generator[AsyncMock]:
    """Isolate config flows from platform setup."""
    with patch(
        "homeassistant.components.busybar.async_setup_entry", return_value=None
    ) as setup:
        yield setup
