"""Common fixtures for the De Lijn tests."""

from collections.abc import Generator
from datetime import datetime
from unittest.mock import AsyncMock, MagicMock, create_autospec, patch
from zoneinfo import ZoneInfo

from pydelijn import DeLijnClient, Line, Passage, Stop
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.delijn.const import (
    CONF_NUMBER_OF_DEPARTURES,
    CONF_STOP_NUMBER,
    DOMAIN,
    SUBENTRY_TYPE_STOP,
)
from homeassistant.config_entries import ConfigSubentryData
from homeassistant.const import CONF_API_KEY

BRUSSELS = ZoneInfo("Europe/Brussels")

API_KEY = "test-api-key"
STOP_NUMBER = "200455"
NUMBER_OF_DEPARTURES = 3

STOP = Stop(
    entity_number="2",
    number=STOP_NUMBER,
    name="Brugsepoort (Begijnhoflaan)",
    municipality="Gent",
)

# Search results carry the municipality in the name.
SEARCH_STOP = Stop(
    entity_number="2",
    number=STOP_NUMBER,
    name="Gent Brugsepoort (Begijnhoflaan)",
    distance=120,
)

OTHER_STOP = Stop(entity_number="2", number="200456", name="Rabot")

TRAM_LINE = Line(
    entity_number="2",
    number="56",
    public_number="T4",
    description="Sint-Pietersstation - Rabot - Muide - Lange Steenstraat",
    transport_type="tram",
    colour_front_hex="#FFFFFF",
    colour_front_border_hex="#000000",
    colour_back_hex="#BB0022",
    colour_back_border_hex="#BB0022",
    colour_front_code="WI",
    colour_front_border_code="ZW",
    colour_back_code="RO",
    colour_back_border_code="RO",
)

BUS_LINE = Line(
    entity_number="2",
    number="12",
    public_number="12a",
    description="Gent - Zelzate",
    transport_type="bus",
)

TEXT_LINE = Line(entity_number="2", number="N1")

PASSAGES = [
    Passage(
        line=TRAM_LINE,
        direction="TERUG",
        destination="Gent Sint-Pietersstation",
        due_at_schedule=datetime(2026, 12, 2, 14, 57, tzinfo=BRUSSELS),
        due_at_realtime=datetime(2026, 12, 2, 15, 1, 37, tzinfo=BRUSSELS),
        is_realtime=True,
    ),
    Passage(
        line=BUS_LINE,
        direction="HEEN",
        destination="Zelzate",
        due_at_schedule=datetime(2026, 12, 2, 15, 10, tzinfo=BRUSSELS),
    ),
    Passage(line=TEXT_LINE, cancelled=True),
]


@pytest.fixture
def stop_subentry_data() -> ConfigSubentryData:
    """Return the subentry data of the sample stop."""
    return ConfigSubentryData(
        data={
            CONF_STOP_NUMBER: STOP_NUMBER,
            CONF_NUMBER_OF_DEPARTURES: NUMBER_OF_DEPARTURES,
        },
        subentry_id="01JSTOP0000000000000000001",
        subentry_type=SUBENTRY_TYPE_STOP,
        title="Brugsepoort (Begijnhoflaan), Gent",
        unique_id=STOP_NUMBER,
    )


@pytest.fixture
def mock_config_entry() -> MockConfigEntry:
    """Return a config entry with only an API key."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="De Lijn",
        data={CONF_API_KEY: API_KEY},
    )


@pytest.fixture
def mock_config_entry_with_stop(
    stop_subentry_data: ConfigSubentryData,
) -> MockConfigEntry:
    """Return a config entry with one stop subentry."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="De Lijn",
        data={CONF_API_KEY: API_KEY},
        subentries_data=[stop_subentry_data],
    )


@pytest.fixture
def mock_client() -> Generator[MagicMock]:
    """Patch the De Lijn client for the entry and the config flows."""
    client = create_autospec(DeLijnClient, instance=True)
    client.get_stop.return_value = STOP
    client.get_stops_near.return_value = [SEARCH_STOP]
    client.search_stops.return_value = [SEARCH_STOP, OTHER_STOP]
    client.get_passages.return_value = PASSAGES
    with (
        patch("homeassistant.components.delijn.DeLijnClient", return_value=client),
        patch(
            "homeassistant.components.delijn.config_flow.DeLijnClient",
            return_value=client,
        ),
    ):
        yield client


@pytest.fixture
def mock_setup_entry() -> Generator[AsyncMock]:
    """Mock setting up a config entry."""
    with patch(
        "homeassistant.components.delijn.async_setup_entry", return_value=None
    ) as mock_setup:
        yield mock_setup
