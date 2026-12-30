"""Fixtures for Moon integration tests."""

from collections.abc import Generator
from unittest.mock import patch

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.moon.const import DOMAIN


@pytest.fixture
def mock_config_entry() -> MockConfigEntry:
    """Return the default mocked config entry."""
    return MockConfigEntry(
        title="Moon",
        domain=DOMAIN,
        entry_id="01JMOON0000000000000000000",
    )


@pytest.fixture
def mock_setup_entry() -> Generator[None]:
    """Mock setting up a config entry."""
    with patch("homeassistant.components.moon.async_setup_entry", return_value=None):
        yield
