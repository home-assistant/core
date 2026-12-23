"""Common fixtures for the GPSD tests."""

from collections.abc import Generator
from unittest.mock import AsyncMock, patch

import pytest

from homeassistant.components.gpsd.const import DEFAULT_PORT

from . import FakeGPSDClient


@pytest.fixture
def mock_setup_entry() -> Generator[AsyncMock]:
    """Override async_setup_entry."""
    with patch(
        "homeassistant.components.gpsd.async_setup_entry", return_value=None
    ) as mock_setup_entry:
        yield mock_setup_entry


@pytest.fixture
def gpsd_client() -> FakeGPSDClient:
    """Return a fake GPSD client."""
    return FakeGPSDClient(
        connection_args={"host": "127.0.0.1", "port": DEFAULT_PORT},
        reconnect=2,
    )
