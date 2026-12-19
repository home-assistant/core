"""Test helpers for Tibber."""

from collections.abc import AsyncGenerator
import time
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.typing import RecorderInstanceContextManager
import tibber
from tibber.data_api import PriceInterval

from homeassistant.components.application_credentials import (
    DOMAIN as APPLICATION_CREDENTIALS_DOMAIN,
    ClientCredential,
    async_import_client_credential,
)
from homeassistant.components.recorder import Recorder
from homeassistant.components.tibber.const import AUTH_IMPLEMENTATION, DOMAIN
from homeassistant.const import CONF_ACCESS_TOKEN, Platform
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util


@pytest.fixture
async def mock_recorder_before_hass(
    async_test_recorder: RecorderInstanceContextManager,
) -> None:
    """Set up recorder before hass fixture runs."""


def create_tibber_device(
    device_id: str = "device-id",
    external_id: str = "external-id",
    name: str = "Test Device",
    brand: str = "Tibber",
    model: str = "Gen1",
    home_id: str = "home-id",
    state_of_charge: float | None = None,
    connector_status: str | None = None,
    charging_status: str | None = None,
    device_status: str | None = None,
    is_online: str | None = None,
    sensor_values: dict[str, Any] | None = None,
) -> tibber.data_api.TibberDevice:
    """Create a fake Tibber Data API device.

    Args:
        device_id: Device ID.
        external_id: External device ID.
        name: Device name.
        brand: Device brand.
        model: Device model.
        home_id: Home ID.
        state_of_charge: Battery state of charge (for regular sensors).
        connector_status: Connector status (for binary sensors).
        charging_status: Charging status (for binary sensors).
        device_status: Device on/off status (for binary sensors).
        is_online: Device online status (for binary sensors).
        sensor_values: Dictionary mapping sensor IDs to their values
            for additional sensors.
    """
    capabilities = []

    # Add regular sensor capabilities
    if state_of_charge is not None:
        capabilities.append(
            {
                "id": "storage.stateOfCharge",
                "value": state_of_charge,
                "description": "State of charge",
                "unit": "%",
            }
        )
        capabilities.append(
            {
                "id": "unknown.sensor.id",
                "value": None,
                "description": "Unknown",
                "unit": "",
            }
        )

    if connector_status is not None:
        capabilities.append(
            {
                "id": "connector.status",
                "value": connector_status,
                "description": "Connector status",
                "unit": "",
            }
        )

    if charging_status is not None:
        capabilities.append(
            {
                "id": "charging.status",
                "value": charging_status,
                "description": "Charging status",
                "unit": "",
            }
        )

    if device_status is not None:
        capabilities.append(
            {
                "id": "onOff",
                "value": device_status,
                "description": "Device status",
                "unit": "",
            }
        )

    if is_online is not None:
        capabilities.append(
            {
                "id": "isOnline",
                "value": is_online,
                "description": "Device online status",
                "unit": "",
            }
        )

    if sensor_values:
        for sensor_id, value in sensor_values.items():
            capabilities.append(
                {
                    "id": sensor_id,
                    "value": value,
                    "description": sensor_id.replace(".", " ").title(),
                    "unit": "",
                }
            )

    device_data = {
        "id": device_id,
        "externalId": external_id,
        "info": {
            "name": name,
            "brand": brand,
            "model": model,
        },
        "capabilities": capabilities,
    }
    return tibber.data_api.TibberDevice(device_data, home_id=home_id)


def create_tibber_home(
    *,
    current_price: float | None = 1.25,
    prices: list[PriceInterval] | None = None,
    current_price_interval: PriceInterval | None = None,
) -> MagicMock:
    """Create a mocked Tibber home with an active subscription."""
    home = MagicMock()
    home.home_id = "home-id"
    home.name = "Home"
    home.currency = "NOK"
    home.price_unit = "NOK/kWh"
    home.prices = prices or []
    home.current_price_interval = current_price_interval
    home.has_active_subscription = True
    home.has_real_time_consumption = False
    home.live_event_devices = []
    home.subscribe_live_measurements = AsyncMock()
    home.last_data_timestamp = None
    home.update_prices = AsyncMock(return_value=None)
    home.get_prices = AsyncMock(return_value=[])
    home.current_price_data = MagicMock(
        return_value=(current_price, dt_util.utcnow(), 0.4)
    )
    home.current_attributes = MagicMock(
        return_value={
            "max_price": 1.8,
            "avg_price": 1.2,
            "min_price": 0.8,
            "off_peak_1": 0.9,
            "peak": 1.7,
            "off_peak_2": 1.0,
        }
    )
    home.month_cost = 111.1
    home.peak_hour = 2.5
    home.peak_hour_time = dt_util.utcnow()
    home.month_cons = 222.2
    home.hourly_consumption_data = []
    home.hourly_production_data = []
    home.info = {}

    async def update_info() -> None:
        home.info = {
            "viewer": {
                "home": {
                    "appNickname": "Home",
                    "address": {"address1": "Street 1"},
                    "meteringPointData": {
                        "gridCompany": "GridCo",
                        "estimatedAnnualConsumption": 12000,
                    },
                }
            }
        }

    home.update_info = AsyncMock(side_effect=update_info)
    return home


@pytest.fixture
def config_entry(hass: HomeAssistant) -> MockConfigEntry:
    """Tibber config entry."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_ACCESS_TOKEN: "token",
            AUTH_IMPLEMENTATION: DOMAIN,
            "token": {
                "access_token": "test-token",
                "refresh_token": "refresh-token",
                "token_type": "Bearer",
                "expires_at": time.time() + 3600,
            },
        },
        unique_id="tibber",
    )
    config_entry.add_to_hass(hass)
    return config_entry


@pytest.fixture
def tibber_client_cls() -> AsyncGenerator[MagicMock]:
    """Patch the Tibber class used by the integration."""
    unique_user_id = "unique_user_id"
    title = "title"

    with patch(
        "tibber.Tibber",
        autospec=True,
    ) as mock_tibber:
        tibber_mock = mock_tibber.return_value
        tibber_mock.update_info = AsyncMock(return_value=True)
        tibber_mock.user_id = unique_user_id
        tibber_mock.name = title
        tibber_mock.rt_disconnect = AsyncMock()
        tibber_mock.get_homes = MagicMock(return_value=[])
        tibber_mock.fetch_consumption_data_active_homes = AsyncMock(return_value=None)
        tibber_mock.fetch_production_data_active_homes = AsyncMock(return_value=None)
        tibber_mock.set_access_token = AsyncMock()

        data_api_mock = MagicMock()
        data_api_mock.get_all_devices = AsyncMock(return_value={})
        data_api_mock.update_devices = AsyncMock(return_value={})
        data_api_mock.get_userinfo = AsyncMock()
        tibber_mock.data_api = data_api_mock

        yield mock_tibber


@pytest.fixture
def tibber_mock(tibber_client_cls: MagicMock) -> MagicMock:
    """Return the patched Tibber client instance."""
    return tibber_client_cls.return_value


@pytest.fixture
def realtime_home(tibber_mock: MagicMock) -> MagicMock:
    """Return a home with a running realtime subscription."""
    home = create_tibber_home()
    home.has_real_time_consumption = True
    home.live_event_devices = [tibber.LiveEventDevice(id="pulse", type="pulse")]
    home.rt_subscription_running = True
    tibber_mock.get_homes.return_value = [home]
    return home


@pytest.fixture
def data_api_client_mock(tibber_mock: MagicMock) -> MagicMock:
    """Return the patched Tibber Data API client mock."""
    return tibber_mock.data_api


@pytest.fixture
async def mock_tibber_setup(
    recorder_mock: Recorder,
    config_entry: MockConfigEntry,
    hass: HomeAssistant,
    tibber_mock: MagicMock,
    setup_credentials: None,
) -> MagicMock:
    """Mock tibber entry setup."""
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    return tibber_mock


@pytest.fixture
async def setup_credentials(hass: HomeAssistant) -> None:
    """Set up application credentials for the OAuth flow."""
    assert await async_setup_component(hass, APPLICATION_CREDENTIALS_DOMAIN, {})
    await async_import_client_credential(
        hass,
        DOMAIN,
        ClientCredential("test-client-id", "test-client-secret"),
        DOMAIN,
    )


@pytest.fixture
def platforms() -> list[Platform]:
    """Fixture to specify platforms to test."""
    return [Platform.BINARY_SENSOR, Platform.SENSOR]


@pytest.fixture(autouse=True)
async def mock_patch_platforms(platforms: list[Platform]) -> AsyncGenerator[None]:
    """Fixture to set up platforms for tests."""
    with patch(f"homeassistant.components.{DOMAIN}.PLATFORMS", platforms):
        yield
