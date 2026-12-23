"""Fixtures for the Mijn Farmad Apotheek tests."""

from collections.abc import Generator
from unittest.mock import MagicMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.mijn_farmad_apotheek.const import DOMAIN

from . import (
    API_ACCOUNT_FULL_NAME,
    API_ACCOUNT_ID,
    ENTRY_DATA,
    MOCK_ENTRY_ID,
    configure_mock_client,
)


@pytest.fixture
def mock_config_entry() -> MockConfigEntry:
    """Return the default mocked config entry."""
    return MockConfigEntry(
        domain=DOMAIN,
        title=API_ACCOUNT_FULL_NAME,
        data=ENTRY_DATA,
        unique_id=API_ACCOUNT_ID,
        entry_id=MOCK_ENTRY_ID,
    )


@pytest.fixture
def mock_farmad_client() -> Generator[MagicMock]:
    """Patch FarmadClient with one mock for the integration and the config flow."""
    with (
        patch(
            "homeassistant.components.mijn_farmad_apotheek.FarmadClient",
            autospec=True,
        ) as mock_client,
        patch(
            "homeassistant.components.mijn_farmad_apotheek.config_flow.FarmadClient",
            new=mock_client,
        ),
    ):
        configure_mock_client(mock_client.return_value)
        yield mock_client


@pytest.fixture
def mock_setup_entry() -> Generator[MagicMock]:
    """Patch setup to isolate config flow tests."""
    with patch(
        "homeassistant.components.mijn_farmad_apotheek.async_setup_entry",
        return_value=None,
    ) as mock_setup:
        yield mock_setup
