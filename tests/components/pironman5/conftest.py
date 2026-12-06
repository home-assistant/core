"""Fixtures for Pironman 5 tests."""

from collections.abc import Generator
from unittest.mock import AsyncMock, MagicMock, patch

from pironman import PironmanDeviceInfo
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.pironman5.const import DOMAIN

from .const import MAC, SENSOR_DATA, USER_INPUT


@pytest.fixture
def mock_client() -> Generator[MagicMock]:
    """Mock the external Pironman API."""
    client = MagicMock()

    client.async_get_device_info = AsyncMock(return_value={"model": "pironman5-max"})
    client.async_get_device_metadata = AsyncMock(
        return_value=PironmanDeviceInfo.from_api(
            {
                "id": "pironman5-max",
                "name": "Pironman 5 Max",
                "version": "1.3.21",
                "peripherals": [],
            }
        )
    )
    client.async_get_device_identity = AsyncMock(return_value=MAC)
    client.async_get_data = AsyncMock(return_value=SENSOR_DATA.copy())

    with (
        patch(
            "homeassistant.components.pironman5.config_flow.PironmanClient",
            return_value=client,
        ),
        patch(
            "homeassistant.components.pironman5.coordinator.PironmanClient",
            return_value=client,
        ),
    ):
        yield client


@pytest.fixture
def mock_setup_entry() -> Generator[AsyncMock]:
    """Mock integration setup for config flow tests."""
    with patch(
        "homeassistant.components.pironman5.async_setup_entry",
        return_value=None,
    ) as mock_setup:
        yield mock_setup


@pytest.fixture
def mock_config_entry() -> MockConfigEntry:
    """Return a Pironman config entry."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="Pironman 5",
        unique_id=MAC,
        data=USER_INPUT.copy(),
    )
