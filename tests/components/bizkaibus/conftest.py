"""Fixtures for the Bizkaibus integration tests."""

from collections.abc import Generator
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.bizkaibus.const import (
    CONF_LINE_IDS,
    CONF_LINES,
    CONF_STOP_ID,
    DOMAIN,
)
from homeassistant.core import HomeAssistant

STOP_ID = "1234"
LINES = {"A": "Route A", "B": "Route B"}


@pytest.fixture
def mock_config_entry() -> MockConfigEntry:
    """Return the default mocked config entry."""
    return MockConfigEntry(
        title=f"{STOP_ID} Central Station",
        domain=DOMAIN,
        data={CONF_STOP_ID: STOP_ID},
        options={CONF_LINE_IDS: list(LINES), CONF_LINES: LINES},
        unique_id=STOP_ID,
    )


@pytest.fixture
def mock_setup_entry() -> Generator[AsyncMock]:
    """Mock setting up a config entry."""
    with patch(
        "homeassistant.components.bizkaibus.async_setup_entry", return_value=None
    ) as mock_setup:
        yield mock_setup


@pytest.fixture
def mock_bizkaibus_api_class() -> Generator[MagicMock]:
    """Return a mocked Bizkaibus API class for the integration and config flow."""
    client = MagicMock()
    client.test_connection = AsyncMock(return_value=True)
    client.get_lines_on_stop = AsyncMock(
        return_value=[
            SimpleNamespace(id=line_id, route=route) for line_id, route in LINES.items()
        ]
    )
    client.get_timetable = AsyncMock(
        return_value=SimpleNamespace(
            id=f"stop_{STOP_ID}",
            name="Central Station",
            arrivals={
                "A": SimpleNamespace(
                    line=SimpleNamespace(id="A", route="Route A"),
                    nearest_arrival=SimpleNamespace(time=3),
                    next_arrival=SimpleNamespace(time=18),
                ),
                "B": SimpleNamespace(
                    line=SimpleNamespace(id="B", route="Route B"),
                    nearest_arrival=SimpleNamespace(time=10),
                    next_arrival=None,
                ),
            },
        )
    )
    with (
        patch("homeassistant.components.bizkaibus.BizkaibusAPI") as mock_api_class,
        patch(
            "homeassistant.components.bizkaibus.config_flow.BizkaibusAPI",
            new=mock_api_class,
        ),
    ):
        mock_api_class.create = AsyncMock(return_value=client)
        yield mock_api_class


@pytest.fixture
def mock_bizkaibus_api(mock_bizkaibus_api_class: MagicMock) -> MagicMock:
    """Return the mocked Bizkaibus API client."""
    return mock_bizkaibus_api_class.create.return_value


@pytest.fixture
async def init_integration(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_bizkaibus_api: MagicMock,
) -> MockConfigEntry:
    """Set up the Bizkaibus integration for testing."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    return mock_config_entry
