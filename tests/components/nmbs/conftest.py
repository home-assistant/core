"""NMBS tests configuration."""

from collections.abc import Generator
from unittest.mock import AsyncMock, patch

from pyrail.models import StationsApiResponse
import pytest
from pytest_homeassistant.common import MockConfigEntry, load_json_object_fixture

from homeassistant.components.nmbs.const import (
    CONF_STATION_FROM,
    CONF_STATION_TO,
    DOMAIN,
)


@pytest.fixture
def mock_setup_entry() -> Generator[AsyncMock]:
    """Override async_setup_entry."""
    with patch(
        "homeassistant.components.nmbs.async_setup_entry",
        return_value=None,
    ) as mock_setup_entry:
        yield mock_setup_entry


@pytest.fixture
def mock_nmbs_client() -> Generator[AsyncMock]:
    """Mock a NMBS client."""
    with (
        patch(
            "homeassistant.components.nmbs.IRail",
            autospec=True,
        ) as mock_client,
        patch(
            "homeassistant.components.nmbs.config_flow.IRail",
            new=mock_client,
        ),
        patch(
            "homeassistant.components.nmbs.sensor.IRail",
            new=mock_client,
        ),
    ):
        client = mock_client.return_value
        client.get_stations.return_value = StationsApiResponse.from_dict(
            load_json_object_fixture("stations.json", DOMAIN)
        )
        yield client


@pytest.fixture
def mock_config_entry() -> MockConfigEntry:
    """Mock a config entry."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="Train from Brussel-Noord/Bruxelles-Nord to Brussel-Zuid/Bruxelles-Midi",
        data={
            CONF_STATION_FROM: "BE.NMBS.008812005",
            CONF_STATION_TO: "BE.NMBS.008814001",
        },
        unique_id="BE.NMBS.008812005_BE.NMBS.008814001",
    )


@pytest.fixture
def mock_second_config_entry() -> MockConfigEntry:
    """Mock a config entry for the reverse trip of mock_config_entry."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="Train from Brussel-Zuid/Bruxelles-Midi to Brussel-Noord/Bruxelles-Nord",
        data={
            CONF_STATION_FROM: "BE.NMBS.008814001",
            CONF_STATION_TO: "BE.NMBS.008812005",
        },
        unique_id="BE.NMBS.008814001_BE.NMBS.008812005",
    )
