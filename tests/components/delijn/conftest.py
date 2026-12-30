"""Common fixtures for the De Lijn tests."""

from collections.abc import Generator
from datetime import datetime
from unittest.mock import AsyncMock, MagicMock, patch
from zoneinfo import ZoneInfo

from pydelijn import Line, Passage, Stop
import pytest

BRUSSELS = ZoneInfo("Europe/Brussels")

STOP_ID = "200455"
NUMBER_OF_DEPARTURES = 2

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
]


@pytest.fixture
def mock_client() -> Generator[MagicMock]:
    """Mock the De Lijn client."""
    with patch(
        "homeassistant.components.delijn.sensor.DeLijnClient", autospec=True
    ) as client_class:
        client = client_class.return_value
        client.get_stop = AsyncMock(
            return_value=Stop(
                entity_number="2",
                number=STOP_ID,
                name="Brugsepoort (Begijnhoflaan)",
                municipality="Gent",
            )
        )
        client.get_passages = AsyncMock(return_value=PASSAGES)
        yield client
