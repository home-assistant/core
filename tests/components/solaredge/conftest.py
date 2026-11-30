"""Common fixtures for the SolarEdge tests."""

from collections.abc import Awaitable, Callable, Generator
from datetime import datetime
from typing import Any
from unittest.mock import AsyncMock, Mock, patch

from aiosolaredge.v2 import AbstractAuth
import pytest
from pytest_homeassistant.common import MockConfigEntry, load_json_object_fixture
from solaredge_web import EnergyData

from homeassistant.components.solaredge.const import CONF_SITE_ID, DOMAIN
from homeassistant.const import CONF_API_KEY, CONF_PASSWORD, CONF_USERNAME
from homeassistant.util import dt as dt_util

SITE_ID = "1a2b3c4d5e6f7g8h"
API_KEY = "a1b2c3d4e5f6g7h8"
USERNAME = "test-username"
PASSWORD = "test-password"


@pytest.fixture
def mock_setup_entry() -> Generator[AsyncMock]:
    """Override async_setup_entry."""
    with patch(
        "homeassistant.components.solaredge.async_setup_entry",
        return_value=None,
    ) as mock_setup_entry:
        yield mock_setup_entry


@pytest.fixture
def mock_config_entry() -> MockConfigEntry:
    """Return a MockConfigEntry with API key auth."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="SolarEdge",
        unique_id=SITE_ID,
        data={CONF_SITE_ID: SITE_ID, CONF_API_KEY: API_KEY},
    )


@pytest.fixture
def mock_config_entry_web_login() -> MockConfigEntry:
    """Return a MockConfigEntry with web login auth."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="SolarEdge",
        unique_id=SITE_ID,
        data={
            CONF_SITE_ID: SITE_ID,
            CONF_USERNAME: USERNAME,
            CONF_PASSWORD: PASSWORD,
        },
    )


@pytest.fixture(name="solaredge_api")
def mock_solaredge_api_fixture() -> Generator[Mock]:
    """Mock a successful SolarEdge Monitoring API."""
    api = Mock()
    api.get_details = AsyncMock(
        return_value=load_json_object_fixture("details.json", DOMAIN)
    )
    api.get_overview = AsyncMock(
        return_value=load_json_object_fixture("overview.json", DOMAIN)
    )
    api.get_inventory = AsyncMock(
        return_value=load_json_object_fixture("inventory.json", DOMAIN)
    )
    api.get_current_power_flow = AsyncMock(
        return_value=load_json_object_fixture("power_flow.json", DOMAIN)
    )
    api.get_energy_details = AsyncMock(
        return_value=load_json_object_fixture("energy_details.json", DOMAIN)
    )
    api.get_storage_data = AsyncMock(
        return_value=load_json_object_fixture("storage_data.json", DOMAIN)
    )
    with (
        patch(
            "homeassistant.components.solaredge.config_flow.aiosolaredge.SolarEdge",
            return_value=api,
        ),
        patch(
            "homeassistant.components.solaredge.SolarEdge",
            return_value=api,
        ),
    ):
        yield api


@pytest.fixture(name="solaredge_web_api")
def mock_solaredge_web_api_fixture() -> Generator[AsyncMock]:
    """Mock a successful SolarEdge Web API."""
    with (
        patch(
            "homeassistant.components.solaredge.config_flow.SolarEdgeWeb", autospec=True
        ) as mock_web_api_flow,
        patch(
            "homeassistant.components.solaredge.coordinator.SolarEdgeWeb", autospec=True
        ) as mock_web_api_coord,
    ):
        # Ensure both patches use the same mock instance
        api = mock_web_api_flow.return_value
        mock_web_api_coord.return_value = api
        api.async_get_equipment.return_value = {
            "7A012345-CA": {"name": "Optimizer 1.1", "type": "OPTIMIZER"},
            "7A012346-CA": {"name": "Optimizer 1.2", "type": "OPTIMIZER"},
        }
        api.async_get_energy_data.return_value = [
            EnergyData(
                start_time=dt_util.as_utc(datetime(2025, 1, 1, 10, 0)),
                values={"7A012345-CA": 10.0, "7A012346-CA": 20.0},
            ),
        ]
        yield api


class SolarEdgeV2Api:
    """Stand-in for aiosolaredge.v2.SolarEdgeV2, shared by every client built.

    Each call fetches the token from the integration's auth first, as the
    library does per request, so budget reservation is still exercised. Set a
    method's return value or exception in ``responses``; ``calls`` lists the
    methods that reached SolarEdge, in order.
    """

    def __init__(self) -> None:
        """Initialize with no responses and no calls."""
        self.responses: dict[str, Any] = {}
        self.calls: list[str] = []

    def __call__(self, auth: AbstractAuth) -> SolarEdgeV2Client:
        """Build a client for the integration, as SolarEdgeV2(auth) would."""
        return SolarEdgeV2Client(self, auth)


class SolarEdgeV2Client:
    """One client bound to the integration's auth."""

    def __init__(self, api: SolarEdgeV2Api, auth: AbstractAuth) -> None:
        """Initialize."""
        self._api = api
        self._auth = auth

    def __getattr__(self, name: str) -> Callable[..., Awaitable[Any]]:
        """Return an async method that answers from the configured responses."""

        async def call(*args: Any, **kwargs: Any) -> Any:
            await self._auth.async_get_access_token()
            self._api.calls.append(name)
            result = self._api.responses[name]
            if isinstance(result, BaseException):
                raise result
            return result

        return call


@pytest.fixture(name="v2_api")
def mock_v2_api_fixture() -> Generator[SolarEdgeV2Api]:
    """Replace the V2 client the coordinator and config flow build."""
    api = SolarEdgeV2Api()
    with (
        patch("homeassistant.components.solaredge.coordinator.SolarEdgeV2", api),
        patch("homeassistant.components.solaredge.config_flow.SolarEdgeV2", api),
    ):
        yield api


@pytest.fixture(name="token_request")
def mock_token_request_fixture() -> Generator[AsyncMock]:
    """Replace the library's OAuth token request."""
    with patch(
        "homeassistant.components.solaredge.application_credentials.async_request_token"
    ) as request:
        yield request
