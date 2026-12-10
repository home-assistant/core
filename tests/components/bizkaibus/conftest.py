"""Fixtures for the Bizkaibus integration tests."""

from collections.abc import Generator
from unittest.mock import AsyncMock, MagicMock, patch

from bizkaibus import BizkaibusArrival, BizkaibusArrivalTime, BizkaibusLine
import pytest


@pytest.fixture
def mock_bizkaibus_api_class() -> Generator[MagicMock]:
    """Mock the Bizkaibus API class."""
    with patch(
        "homeassistant.components.bizkaibus.sensor.BizkaibusAPI", autospec=True
    ) as mock_api_class:
        api = mock_api_class.return_value
        mock_api_class.create.return_value = api
        api.get_next_arrivals.return_value = BizkaibusArrival(
            MagicMock(spec=BizkaibusLine), BizkaibusArrivalTime(5)
        )
        yield mock_api_class


@pytest.fixture
def mock_bizkaibus_api(mock_bizkaibus_api_class: MagicMock) -> AsyncMock:
    """Return the mocked Bizkaibus API client."""
    return mock_bizkaibus_api_class.return_value
