"""Fixtures for nuki tests."""

from collections.abc import Generator
import time
from unittest.mock import Mock, patch

import pytest
import requests_mock


@pytest.fixture(autouse=True)
def mock_bridge_pacing() -> Generator[None]:
    """Skip pynuki's request pacing and retry sleeps."""
    with patch("pynuki.bridge.time", Mock(wraps=time, sleep=Mock())):
        yield


@pytest.fixture
def mock_nuki_requests() -> Generator[requests_mock.Mocker]:
    """Mock nuki HTTP requests."""
    with requests_mock.Mocker() as mock:
        yield mock
