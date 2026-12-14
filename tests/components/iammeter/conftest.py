"""Fixtures for IamMeter tests."""

from collections.abc import Generator
from unittest.mock import MagicMock, patch

import pytest

from . import MOCK_DATA


@pytest.fixture
def mock_meter() -> Generator[MagicMock]:
    """Mock the library's HTTP read."""
    with patch("iammeter.client.Client.get_data", return_value=MOCK_DATA) as read:
        yield read
