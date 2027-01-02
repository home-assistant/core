"""Common fixtures for the No-IP.com tests."""

from collections.abc import Generator
from unittest.mock import AsyncMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.no_ip.const import DOMAIN
from homeassistant.const import CONF_DOMAIN, CONF_PASSWORD, CONF_USERNAME

TEST_DOMAIN = "test.example.com"

TEST_USER_INPUT = {
    CONF_DOMAIN: TEST_DOMAIN,
    CONF_USERNAME: "abc@123.com",
    CONF_PASSWORD: "xyz789",
}


@pytest.fixture
def mock_setup_entry() -> Generator[AsyncMock]:
    """Override async_setup_entry."""
    with patch(
        "homeassistant.components.no_ip.async_setup_entry", return_value=None
    ) as mock_setup_entry:
        yield mock_setup_entry


@pytest.fixture
def mock_config_entry() -> MockConfigEntry:
    """Mock a No-IP.com config entry."""
    return MockConfigEntry(domain=DOMAIN, title=TEST_DOMAIN, data=TEST_USER_INPUT)
