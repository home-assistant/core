"""Common fixtures for the Medcom Inspector BLE tests."""

from collections.abc import Generator
from unittest.mock import MagicMock, patch

import pytest


@pytest.fixture(autouse=True)
def mock_bluetooth(enable_bluetooth: None) -> None:
    """Auto mock bluetooth."""


@pytest.fixture
def mock_ble_device_from_address() -> Generator[MagicMock]:
    """Mock the Bluetooth lookup for a missing device."""
    with patch(
        "homeassistant.components.bluetooth.async_ble_device_from_address",
        return_value=None,
    ) as mock:
        yield mock


@pytest.fixture
def mock_reachability_diagnostics() -> Generator[MagicMock]:
    """Mock the Bluetooth reachability diagnostics."""
    with patch(
        "homeassistant.components.bluetooth.async_address_reachability_diagnostics",
        return_value="mock reachability reason",
    ) as mock:
        yield mock
