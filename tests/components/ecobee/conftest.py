"""Fixtures for tests."""

from collections.abc import Generator
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from pytest_homeassistant.common import load_fixture, load_json_object_fixture
from requests_mock import Mocker

from homeassistant.components.ecobee import ECOBEE_API_KEY, ECOBEE_REFRESH_TOKEN


@pytest.fixture
def thermostat_data() -> dict[str, Any]:
    """Return thermostat API payload."""
    return load_json_object_fixture("ecobee-data.json", "ecobee")


@pytest.fixture(autouse=True)
def requests_mock_fixture(
    requests_mock: Mocker,
    thermostat_data: dict[str, Any],
) -> None:
    """Fixture to provide a requests mocker."""
    requests_mock.get(
        "https://api.ecobee.com/1/thermostat",
        json=thermostat_data,
    )
    requests_mock.post(
        "https://api.ecobee.com/token",
        text=load_fixture("ecobee/ecobee-token.json"),
    )


@pytest.fixture
def mock_ecobee() -> Generator[MagicMock]:
    """Mock an Ecobee object."""
    ecobee = MagicMock()
    ecobee.request_pin.return_value = True
    ecobee.refresh_tokens.return_value = True
    ecobee.thermostats = load_json_object_fixture("ecobee-data.json", "ecobee")[
        "thermostatList"
    ]
    ecobee.get_thermostat = lambda index: ecobee.thermostats[index]

    ecobee.config = {ECOBEE_API_KEY: "mocked_key", ECOBEE_REFRESH_TOKEN: "mocked_token"}
    with patch("homeassistant.components.ecobee.Ecobee", return_value=ecobee):
        yield ecobee
