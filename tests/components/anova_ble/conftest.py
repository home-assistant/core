"""Anova BLE test fixtures."""

from collections.abc import Generator
from unittest.mock import MagicMock, patch

from pyanova_ble import AnovaDeviceInfo, AnovaState, AnovaStatus, TemperatureUnit
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.anova_ble.const import DOMAIN
from homeassistant.const import CONF_ADDRESS, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import format_mac

from . import ANOVA_DISCOVERY_INFO, setup_integration

STOPPED_STATE = AnovaState(
    status=AnovaStatus.STOPPED,
    unit=TemperatureUnit.CELSIUS,
    target_temperature=56.5,
    current_temperature=21.3,
    timer_minutes=0,
    timer_running=False,
    calibration=0.0,
)
RUNNING_STATE = AnovaState(
    status=AnovaStatus.RUNNING,
    unit=TemperatureUnit.CELSIUS,
    target_temperature=56.5,
    current_temperature=55.9,
    timer_minutes=42,
    timer_running=True,
    calibration=0.0,
)


@pytest.fixture(autouse=True)
def mock_bluetooth(enable_bluetooth: None) -> None:
    """Auto mock bluetooth."""


@pytest.fixture
def platforms() -> list[Platform]:
    """Return the platforms to set up."""
    return [
        Platform.BUTTON,
        Platform.CLIMATE,
        Platform.NUMBER,
        Platform.SELECT,
        Platform.SENSOR,
        Platform.SWITCH,
    ]


@pytest.fixture(autouse=True)
def mock_platforms(platforms: list[Platform]) -> Generator[None]:
    """Only set up the platforms a test needs."""
    with patch("homeassistant.components.anova_ble.PLATFORMS", platforms):
        yield


@pytest.fixture
def mock_config_entry() -> MockConfigEntry:
    """Return an Anova BLE config entry."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="Anova",
        data={CONF_ADDRESS: ANOVA_DISCOVERY_INFO.address},
        unique_id=format_mac(ANOVA_DISCOVERY_INFO.address),
    )


@pytest.fixture
def mock_anova() -> Generator[MagicMock]:
    """Mock the Anova Bluetooth client."""
    with (
        patch(
            "homeassistant.components.anova_ble.AnovaBLE", autospec=True
        ) as mock_client_class,
        patch(
            "homeassistant.components.anova_ble.config_flow.AnovaBLE",
            new=mock_client_class,
        ),
    ):
        client = mock_client_class.return_value
        client.address = ANOVA_DISCOVERY_INFO.address
        client.is_connected = False
        client.async_get_state.return_value = STOPPED_STATE
        client.async_get_device_info.return_value = AnovaDeviceInfo(
            firmware_version="2.7.6", serial_number="f56-0123456789a"
        )
        yield client


@pytest.fixture
async def config_entry(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_anova: MagicMock,
) -> MockConfigEntry:
    """Set up an Anova BLE config entry."""
    await setup_integration(hass, mock_config_entry)
    return mock_config_entry
