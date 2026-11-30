"""Fixtures for the Open ERZ tests."""

from collections.abc import Generator
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.openerz.const import CONF_WASTE_TYPE, CONF_ZIP, DOMAIN
from homeassistant.core import HomeAssistant

NEXT_PICKUP = "2026-12-09"


@pytest.fixture
def mock_setup_entry() -> Generator[AsyncMock]:
    """Mock setting up a config entry."""
    with patch(
        "homeassistant.components.openerz.async_setup_entry", return_value=None
    ) as mock_setup_entry:
        yield mock_setup_entry


@pytest.fixture
def mock_openerz_connector() -> Generator[MagicMock]:
    """Mock the OpenERZ connector."""
    with patch(
        "homeassistant.components.openerz.coordinator.OpenERZConnector",
        autospec=True,
    ) as mock_connector_cls:
        connector = mock_connector_cls.return_value
        connector.find_next_pickup.return_value = NEXT_PICKUP
        connector.last_api_response = MagicMock(ok=True)
        yield mock_connector_cls


def set_api_failure(mock_connector_cls: MagicMock, failure: str | None) -> None:
    """Make the mocked API fail the way openerz-api 0.3.0 reports failures."""
    connector = mock_connector_cls.return_value
    connector.find_next_pickup.side_effect = None
    connector.last_api_response = MagicMock(ok=True)
    if failure == "connection_error":
        # openerz-api logs the failed request, then fails on the missing response
        connector.find_next_pickup.side_effect = AttributeError
    elif failure == "http_error":
        # openerz-api logs the error response and returns None
        connector.find_next_pickup.return_value = None
        connector.last_api_response = MagicMock(ok=False)
    elif failure == "invalid_json":
        connector.find_next_pickup.side_effect = ValueError


@pytest.fixture
def mock_config_entry(hass: HomeAssistant) -> MockConfigEntry:
    """Mock an Open ERZ config entry."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_ZIP: 8001, CONF_WASTE_TYPE: "paper"},
        title="Paper 8001",
        unique_id="8001_paper",
    )
    entry.add_to_hass(hass)
    return entry
