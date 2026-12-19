"""Fixtures for the Homematic tests."""

from collections.abc import Generator
from unittest.mock import MagicMock, patch

import pytest


@pytest.fixture
def mock_hm_connection() -> Generator[MagicMock]:
    """Mock the connection to a Homematic hub."""
    with patch(
        "homeassistant.components.homematic.HMConnection", autospec=True
    ) as mock_connection:
        connection = mock_connection.return_value
        connection.getServiceMessages.return_value = [
            ["BidCoS-RF:0", "CONFIG_PENDING", True],
            ["BidCoS-RF:0", "LOWBAT", True],
        ]
        connection.getAllSystemVariables.return_value = {
            "presence": True,
            "level": 2.0,
        }
        yield connection
