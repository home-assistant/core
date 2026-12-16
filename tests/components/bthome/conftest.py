"""Session fixtures."""

from typing import Any

import pytest

from homeassistant.components.bluetooth.passive_update_processor import STORAGE_KEY

from . import make_bluetooth_storage


@pytest.fixture
def mock_bluetooth_storage(
    hass_storage: dict[str, Any], request: pytest.FixtureRequest
) -> None:
    """Load Bluetooth storage before setting up the integration.

    Parametrize with the arguments of make_bluetooth_storage.
    """
    hass_storage.update(make_bluetooth_storage(*getattr(request, "param", ({}, {}))))


@pytest.fixture
def mock_processor_storage(
    hass_storage: dict[str, Any], request: pytest.FixtureRequest
) -> None:
    """Load passive update processor storage before setting up the integration.

    Parametrize with the stored data per config entry id.
    """
    if hasattr(request, "param"):
        hass_storage[STORAGE_KEY] = {"version": 1, "data": request.param}


@pytest.fixture(autouse=True)
def mock_bluetooth(
    mock_bluetooth_storage: None, mock_processor_storage: None, enable_bluetooth: None
) -> None:
    """Auto mock bluetooth."""
