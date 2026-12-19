"""Fixtures for the Open ERZ tests."""

from collections.abc import Generator
from datetime import date
from unittest.mock import AsyncMock, MagicMock, patch

from openerz_api_async import OpenERZConnectionError, OpenERZResponseError, Pickup
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.openerz.const import CONF_WASTE_TYPE, CONF_ZIP, DOMAIN
from homeassistant.core import HomeAssistant

NEXT_PICKUP = "2026-12-09"
PICKUP = Pickup(
    date=date(2026, 12, 9),
    waste_type="paper",
    region="zurich",
    area="8001",
    zip_code=8001,
    station="",
    description="",
)


@pytest.fixture
def mock_setup_entry() -> Generator[AsyncMock]:
    """Mock setting up a config entry."""
    with patch(
        "homeassistant.components.openerz.async_setup_entry", return_value=None
    ) as mock_setup_entry:
        yield mock_setup_entry


@pytest.fixture
def mock_openerz_client() -> Generator[MagicMock]:
    """Mock the OpenERZ client."""
    with (
        patch(
            "homeassistant.components.openerz.coordinator.OpenERZClient",
            autospec=True,
        ) as mock_client_cls,
        patch(
            "homeassistant.components.openerz.config_flow.OpenERZClient",
            new=mock_client_cls,
        ),
    ):
        mock_client_cls.return_value.get_next_pickup.return_value = PICKUP
        yield mock_client_cls


def set_api_failure(mock_client_cls: MagicMock, failure: str | None) -> None:
    """Make the mocked API fail."""
    mock_client_cls.return_value.get_next_pickup.side_effect = {
        None: None,
        "connection_error": OpenERZConnectionError("Connection timed out"),
        "response_error": OpenERZResponseError("Status 503"),
    }[failure]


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
