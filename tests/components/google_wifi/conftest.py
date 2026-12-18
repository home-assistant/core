"""Shared Google Wifi test helpers."""

from collections.abc import Generator
from typing import Any
from unittest.mock import AsyncMock, patch

import aiohttp
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from homeassistant.components.google_wifi.const import DOMAIN
from homeassistant.const import CONF_HOST

from .const import DEFAULT_RESPONSE, RESOURCE_URL


@pytest.fixture
def mock_config_entry() -> MockConfigEntry:
    """Return a Google Wifi config entry."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="Google Wifi",
        data={CONF_HOST: "192.168.86.1"},
        entry_id="01KC3W9QGZ8H6M2T4V7X5N0B1D",
    )


@pytest.fixture
def mock_setup_entry() -> Generator[AsyncMock]:
    """Override async_setup_entry."""
    with patch(
        "homeassistant.components.google_wifi.async_setup_entry", return_value=None
    ) as mock_setup_entry:
        yield mock_setup_entry


@pytest.fixture
def default_status_response() -> dict[str, Any]:
    """Return the default online status payload."""
    return DEFAULT_RESPONSE


@pytest.fixture
def device_response(request: pytest.FixtureRequest) -> dict[str, Any]:
    """Return a parametrized device response from the API."""
    return request.param


@pytest.fixture
def mock_default_status_response(
    aioclient_mock: AiohttpClientMocker, default_status_response: dict[str, Any]
) -> AiohttpClientMocker:
    """Mock the status endpoint for an online Google Wifi router."""
    aioclient_mock.get(RESOURCE_URL, json=default_status_response)
    return aioclient_mock


@pytest.fixture
def mock_device_response(
    aioclient_mock: AiohttpClientMocker, device_response: dict[str, Any]
) -> AiohttpClientMocker:
    """Mock a Google Wifi response for a different device."""
    aioclient_mock.get(RESOURCE_URL, json=device_response)
    return aioclient_mock


@pytest.fixture
def mock_connection_refused(aioclient_mock: AiohttpClientMocker) -> AiohttpClientMocker:
    """Mock a Google Wifi host that refuses the connection."""
    aioclient_mock.get(
        RESOURCE_URL,
        exc=aiohttp.ClientConnectionError("connection refused"),
    )
    return aioclient_mock
