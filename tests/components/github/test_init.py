"""Test the GitHub init file."""

from collections.abc import Callable
import time
from types import MappingProxyType
from unittest.mock import AsyncMock

from aiogithubapi import (
    GitHubAuthenticationException,
    GitHubConnectionException,
    GitHubException,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.github import CONF_REPOSITORY
from homeassistant.components.github.const import (
    CONF_REPOSITORIES,
    DOMAIN,
    SUBENTRY_TYPE_REPOSITORY,
)
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState, ConfigSubentry
from homeassistant.const import CONF_ACCESS_TOKEN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er, icon
from homeassistant.helpers.config_entry_oauth2_flow import (
    DEVICE_FLOW_DEFAULT_EXPIRES_IN,
)

from . import setup_integration
from .const import MOCK_ACCESS_TOKEN


async def test_device_registry_cleanup(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
    github_client: AsyncMock,
) -> None:
    """Test that we remove untracked repositories from the device registry."""
    await setup_integration(hass, mock_config_entry)

    devices = dr.async_entries_for_config_entry(
        registry=device_registry,
        config_entry_id=mock_config_entry.entry_id,
    )

    # One device for the authenticated user, one for the configured repository
    assert len(devices) == 2

    hass.config_entries.async_remove_subentry(
        mock_config_entry, list(mock_config_entry.subentries)[0]
    )
    await hass.async_block_till_done()

    devices = dr.async_entries_for_config_entry(
        registry=device_registry,
        config_entry_id=mock_config_entry.entry_id,
    )

    # Only the user device remains after removing the repository subentry
    assert len(devices) == 1


async def test_subscription_setup(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    github_client: AsyncMock,
) -> None:
    """Test that we setup event subscription."""
    mock_config_entry.add_to_hass(hass)
    await setup_integration(hass, mock_config_entry)
    github_client.repos.events.subscribe.assert_called_once()


@pytest.mark.parametrize(
    ("error", "flow_sources"),
    [
        pytest.param(
            GitHubAuthenticationException("Bad credentials"),
            [SOURCE_REAUTH],
            id="authentication",
        ),
        pytest.param(GitHubException("Server error"), [], id="other"),
    ],
)
async def test_subscription_error(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    github_client: AsyncMock,
    error: GitHubException,
    flow_sources: list[str],
) -> None:
    """Test that a rejected token in the event subscription starts reauthentication."""
    await setup_integration(hass, mock_config_entry)

    await github_client.repos.events.subscribe.call_args.kwargs["error_callback"](error)
    await hass.async_block_till_done()

    assert [
        flow["context"]["source"] for flow in hass.config_entries.flow.async_progress()
    ] == flow_sources


async def test_subscription_cleanup_on_failed_setup(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    github_client: AsyncMock,
) -> None:
    """Test that a failed setup stops the subscriptions it already started."""
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_add_subentry(
        mock_config_entry,
        ConfigSubentry(
            data=MappingProxyType({CONF_REPOSITORY: "home-assistant/frontend"}),
            subentry_type=SUBENTRY_TYPE_REPOSITORY,
            title="Frontend",
            unique_id="home-assistant/frontend",
        ),
    )
    github_client.graphql.side_effect = [
        github_client.graphql.return_value,
        GitHubConnectionException("Connection lost"),
    ]

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    github_client.repos.events.subscribe.assert_called_once()
    github_client.repos.events.unsubscribe.assert_called_once()


async def test_subscription_setup_polling_disabled(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    github_client: AsyncMock,
) -> None:
    """Test that we do not setup event subscription if polling is disabled."""
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(mock_config_entry, pref_disable_polling=True)
    await setup_integration(hass, mock_config_entry)
    github_client.repos.events.subscribe.assert_not_called()

    # Prove that we subscribed if the user enabled polling again
    hass.config_entries.async_update_entry(
        mock_config_entry, pref_disable_polling=False
    )
    await hass.async_block_till_done()
    github_client.repos.events.subscribe.assert_called_once()


async def test_sensor_icons(
    hass: HomeAssistant,
    github_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test to ensure that all sensor entities have an icon definition."""
    await setup_integration(hass, mock_config_entry)
    entities = er.async_entries_for_config_entry(
        entity_registry,
        config_entry_id=mock_config_entry.entry_id,
    )

    icons = await icon.async_get_icons(hass, "entity", integrations=["github"])
    for entity in entities:
        assert entity.translation_key is not None
        assert icons["github"]["sensor"][entity.translation_key] is not None


async def test_minor_v1_v2_migration(
    hass: HomeAssistant,
    github_client: AsyncMock,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test that we migrate minor version 1 to 2 correctly."""
    mock_config_entry = MockConfigEntry(
        domain=DOMAIN,
        title=DOMAIN,
        data={CONF_ACCESS_TOKEN: MOCK_ACCESS_TOKEN},
        options={CONF_REPOSITORIES: ["test/repository"]},
        minor_version=1,
    )
    mock_config_entry.add_to_hass(hass)
    device_entry = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, "test/repository")},
    )
    assert device_entry.config_subentry_id is None

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.options[CONF_REPOSITORIES] == ["test/repository"]
    assert mock_config_entry.version == 2
    assert mock_config_entry.minor_version == 1
    assert len(mock_config_entry.subentries) == 1
    subentry = list(mock_config_entry.subentries.values())[0]
    assert subentry.data[CONF_REPOSITORY] == "test/repository"
    assert subentry.title == "test/repository"
    assert subentry.unique_id == "test/repository"

    assert (device_entry := device_registry.async_get(device_entry.id))
    assert device_entry.config_subentry_id == subentry.subentry_id


@pytest.mark.usefixtures("freezer")
async def test_v1_v2_migration(
    hass: HomeAssistant,
    github_client: AsyncMock,
) -> None:
    """Test that we migrate the access token to a non-expiring OAuth2 token."""
    mock_config_entry = MockConfigEntry(
        domain=DOMAIN,
        title="",
        data={CONF_ACCESS_TOKEN: MOCK_ACCESS_TOKEN},
        minor_version=2,
    )
    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert mock_config_entry.version == 2
    assert mock_config_entry.minor_version == 1
    assert mock_config_entry.data == {
        "auth_implementation": DOMAIN,
        "token": {
            "access_token": MOCK_ACCESS_TOKEN,
            "token_type": "bearer",
            "expires_in": DEVICE_FLOW_DEFAULT_EXPIRES_IN,
            "expires_at": time.time() + DEVICE_FLOW_DEFAULT_EXPIRES_IN,
        },
    }


@pytest.mark.parametrize(
    "failing_call",
    [
        pytest.param(lambda client: client.user.get, id="user"),
        pytest.param(lambda client: client.graphql, id="repository"),
    ],
)
async def test_authentication_failed_starts_reauth(
    hass: HomeAssistant,
    github_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    failing_call: Callable[[AsyncMock], AsyncMock],
) -> None:
    """Test that a rejected token starts reauthentication."""
    failing_call(github_client).side_effect = GitHubAuthenticationException(
        "Bad credentials"
    )

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH
    assert flows[0]["context"]["entry_id"] == mock_config_entry.entry_id
