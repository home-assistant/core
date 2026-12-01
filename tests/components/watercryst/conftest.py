"""Common fixtures for the WATERCryst BIOCAT tests."""

from collections.abc import AsyncGenerator, Generator
from datetime import timedelta
from unittest.mock import AsyncMock, patch

from freezegun.api import FrozenDateTimeFactory
from pyocat.models import DeviceResponse, MeasurementResponse, StateResponse
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components.watercryst.const import DOMAIN
from homeassistant.const import CONF_API_KEY
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from .common import InitIntegrationFunc, TriggerPollFunc
from .helpers import async_load_model_fixture

BIOCAT_SERIAL = "2026123456789123"
CONFIG_ENTRY_ID = "6D9GB5RKL9691HH3RT895JNH56"
DEVICE_NAME = "HA Device"
MODEL_ID = "12000273"
MODEL = "BIOCAT KLS 3000-C"
SW_VERSION = "V01.05.07"
HW_VERSION = "2"


@pytest.fixture
def mock_setup_entry() -> Generator[AsyncMock]:
    """Override async_setup_entry."""
    with patch(
        "homeassistant.components.watercryst.async_setup_entry", return_value=None
    ) as mock_setup_entry:
        yield mock_setup_entry


@pytest.fixture
def mock_config_entry(
    hass: HomeAssistant, mock_api_client: AsyncMock
) -> MockConfigEntry:
    """Default config entry mock."""
    return MockConfigEntry(
        domain=DOMAIN,
        title=BIOCAT_SERIAL,
        unique_id=BIOCAT_SERIAL,
        entry_id=CONFIG_ENTRY_ID,
        data={CONF_API_KEY: "<api-key>"},
    )


@pytest.fixture
async def mock_api_client(hass: HomeAssistant) -> AsyncGenerator[AsyncMock]:
    """Mock WATERCryst Smart Home client."""
    with (
        patch("homeassistant.components.watercryst.AsyncApiClient") as mock,
        patch(
            "homeassistant.components.watercryst.config_flow.AsyncApiClient", new=mock
        ),
    ):
        device_info = await async_load_model_fixture(
            hass, "device_info.json", DeviceResponse
        )
        measurements = await async_load_model_fixture(
            hass, "measurements.json", MeasurementResponse
        )
        state = await async_load_model_fixture(hass, "state.json", StateResponse)

        client = mock.return_value
        client.get_device_info = AsyncMock(return_value=device_info)
        client.get_measurements = AsyncMock(return_value=measurements)
        client.get_state = AsyncMock(return_value=state)
        yield client


@pytest.fixture
async def setup_integration(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Set up the integration for testing."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()


@pytest.fixture
def init_integration(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
) -> InitIntegrationFunc:
    """Initialize the integration."""

    async def run() -> bool:
        mock_config_entry.add_to_hass(hass)
        result = await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()
        return result

    return run


@pytest.fixture
def advance_time(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> TriggerPollFunc:
    """A helper to advance time to trigger a polling event."""

    async def run(interval: timedelta) -> None:
        freezer.tick(interval + timedelta(seconds=1))
        async_fire_time_changed(hass, dt_util.utcnow())
        await hass.async_block_till_done()

    return run
