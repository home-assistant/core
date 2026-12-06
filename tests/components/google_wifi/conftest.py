"""Shared Google Wifi test helpers."""

from typing import Any

import aiohttp
import pytest
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from .const import DEFAULT_RESPONSE, RESOURCE_URL


@pytest.fixture
def default_status_response() -> dict[str, Any]:
    """Return the default online status payload."""
    return DEFAULT_RESPONSE


@pytest.fixture
def mock_default_status_response(
    aioclient_mock: AiohttpClientMocker, default_status_response: dict[str, Any]
) -> AiohttpClientMocker:
    """Mock the status endpoint for an online Google Wifi router."""
    aioclient_mock.get(RESOURCE_URL, json=default_status_response)
    return aioclient_mock


@pytest.fixture
def mock_connection_refused(aioclient_mock: AiohttpClientMocker) -> AiohttpClientMocker:
    """Mock a Google Wifi host that refuses the connection."""
    aioclient_mock.get(
        RESOURCE_URL,
        exc=aiohttp.ClientConnectionError("connection refused"),
    )
    return aioclient_mock
