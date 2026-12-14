"""conftest for the GitHub integration."""

import asyncio
from collections.abc import Generator
import time
from unittest.mock import AsyncMock, MagicMock, patch

from aiogithubapi import GitHubAuthenticatedUserModel, GitHubRateLimitModel
import pytest
from pytest_homeassistant.common import MockConfigEntry, load_json_object_fixture

from homeassistant.components.github.const import (
    CONF_REPOSITORY,
    DOMAIN,
    SUBENTRY_TYPE_REPOSITORY,
)
from homeassistant.config_entries import ConfigSubentryDataWithId
from homeassistant.core import HomeAssistant
from homeassistant.helpers.config_entry_oauth2_flow import (
    DEVICE_FLOW_DEFAULT_EXPIRES_IN,
)
from homeassistant.setup import async_setup_component

from .const import MOCK_ACCESS_TOKEN


@pytest.fixture
def mock_subentries() -> list[ConfigSubentryDataWithId]:
    """Fixture for subentries."""
    return [
        ConfigSubentryDataWithId(
            data={
                CONF_REPOSITORY: "home-assistant/core",
            },
            subentry_type=SUBENTRY_TYPE_REPOSITORY,
            title="Core",
            subentry_id="home-subentry-id",
            unique_id="home-assistant/core",
        )
    ]


@pytest.fixture
def mock_config_entry(
    mock_subentries: list[ConfigSubentryDataWithId],
) -> MockConfigEntry:
    """Return the default mocked config entry."""
    return MockConfigEntry(
        title="",
        domain=DOMAIN,
        data={
            "auth_implementation": DOMAIN,
            "token": {
                "access_token": MOCK_ACCESS_TOKEN,
                "token_type": "bearer",
                "scope": "",
                "expires_in": DEVICE_FLOW_DEFAULT_EXPIRES_IN,
                "expires_at": time.time() + DEVICE_FLOW_DEFAULT_EXPIRES_IN,
            },
        },
        subentries_data=[*mock_subentries],
        version=2,
    )


@pytest.fixture
def mock_setup_entry() -> Generator[None]:
    """Mock setting up a config entry."""
    with patch("homeassistant.components.github.async_setup_entry", return_value=None):
        yield


@pytest.fixture
def poll_sleep() -> Generator[list[float]]:
    """Skip the device flow poll interval and record the requested delays."""
    delays: list[float] = []
    real_sleep = asyncio.sleep

    async def _sleep(delay: float) -> None:
        # Other code yields with sleep(0) while the patch is active
        if delay:
            delays.append(delay)
        await real_sleep(0)

    with patch("homeassistant.helpers.config_entry_oauth2_flow.asyncio.sleep", _sleep):
        yield delays


@pytest.fixture(autouse=True)
async def setup_credentials(hass: HomeAssistant) -> None:
    """Set up the application credentials component."""
    assert await async_setup_component(hass, "application_credentials", {})


@pytest.fixture
def github_client(hass: HomeAssistant) -> Generator[AsyncMock]:
    """Mock GitHub device client."""
    with (
        patch(
            "homeassistant.components.github.config_flow.GitHubAPI",
            autospec=True,
        ) as github_client_mock,
        patch("homeassistant.components.github.GitHubAPI", new=github_client_mock),
        patch(
            "homeassistant.components.github.diagnostics.GitHubAPI",
            new=github_client_mock,
        ),
    ):
        client = github_client_mock.return_value
        client.user.starred = AsyncMock(
            side_effect=[
                MagicMock(
                    is_last_page=False,
                    next_page_number=2,
                    last_page_number=2,
                    data=[MagicMock(full_name="home-assistant/core")],
                ),
                MagicMock(
                    is_last_page=True,
                    data=[MagicMock(full_name="home-assistant/frontend")],
                ),
            ]
        )
        client.user.repos = AsyncMock(
            side_effect=[
                MagicMock(
                    is_last_page=False,
                    next_page_number=2,
                    last_page_number=2,
                    data=[MagicMock(full_name="home-assistant/operating-system")],
                ),
                MagicMock(
                    is_last_page=True,
                    data=[MagicMock(full_name="esphome/esphome")],
                ),
            ]
        )
        rate_limit_mock = AsyncMock()
        rate_limit_mock.data = GitHubRateLimitModel(
            load_json_object_fixture("rate_limit.json", DOMAIN)
        )
        client.rate_limit.return_value = rate_limit_mock
        graphql_mock = AsyncMock()
        graphql_mock.data = load_json_object_fixture("graphql.json", DOMAIN)
        client.graphql.return_value = graphql_mock
        user_response_mock = MagicMock()
        user_response_mock.data = GitHubAuthenticatedUserModel(
            load_json_object_fixture("user.json", DOMAIN)
        )
        client.user.get = AsyncMock(return_value=user_response_mock)
        client.repos.events.subscribe = AsyncMock()
        yield client
