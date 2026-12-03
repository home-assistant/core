"""Tests for built-in integrations that moved to the Marketplace."""

from collections.abc import Generator
from unittest.mock import AsyncMock, Mock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.repairs import (
    process_repair_fix_flow,
    start_repair_fix_flow,
)
from pytest_homeassistant.typing import ClientSessionGenerator

from homeassistant.components.marketplace.base import MarketplaceManager
from homeassistant.components.marketplace.const import DOMAIN
from homeassistant.components.marketplace.enums import DisabledReason
from homeassistant.components.marketplace.exceptions import MarketplaceError
from homeassistant.components.marketplace.moved import (
    async_update_moved_integration_issues,
)
from homeassistant.components.marketplace.repositories.base import Repository
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from homeassistant.loader import (
    MOVED_INTEGRATIONS,
    IntegrationNotFound,
    MovedIntegration,
)
from homeassistant.setup import async_setup_component

from . import setup_integration

MOVED_DOMAIN = "sun"
ISSUE_ID = f"moved_integration_{MOVED_DOMAIN}"
VERSION = "v2.0.0"


@pytest.fixture(autouse=True)
def moved_integrations() -> Generator[None]:
    """Mark the sun integration as moved to the test repository."""
    with patch.dict(
        MOVED_INTEGRATIONS,
        {MOVED_DOMAIN: MovedIntegration(repository="test/test", version=VERSION)},
    ):
        yield


@pytest.fixture
def repository(mock_repository_integration: Repository) -> Repository:
    """Return the catalog repository of the moved integration."""
    mock_repository_integration.data.full_name = "test/test"
    mock_repository_integration.data.category = "integration"
    mock_repository_integration.data.domain = MOVED_DOMAIN
    mock_repository_integration.marketplace.repositories.register(
        mock_repository_integration
    )
    return mock_repository_integration


@pytest.fixture
def mock_install(repository: Repository) -> Generator[AsyncMock]:
    """Mock the install of the custom integration."""
    with patch.object(type(repository), "async_install_repository") as mock:
        yield mock


@pytest.fixture
async def moved_issue(hass: HomeAssistant, marketplace: MarketplaceManager) -> None:
    """Create the issue for the moved integration."""
    assert await async_setup_component(hass, "repairs", {})
    MockConfigEntry(domain=MOVED_DOMAIN).add_to_hass(hass)
    await async_update_moved_integration_issues(hass)


def _mock_integration(built_in: bool) -> Mock:
    """Return the integration the loader finds for the moved domain."""
    integration = Mock(is_built_in=built_in)
    integration.name = "Sun"
    return integration


@pytest.mark.usefixtures("marketplace")
@pytest.mark.parametrize(
    ("has_entry", "integration", "has_issue"),
    [
        pytest.param(True, _mock_integration(True), True, id="built_in_with_entry"),
        pytest.param(False, _mock_integration(True), False, id="no_entry"),
        pytest.param(True, _mock_integration(False), False, id="custom_installed"),
        pytest.param(
            True, IntegrationNotFound(MOVED_DOMAIN), False, id="integration_removed"
        ),
    ],
)
async def test_moved_integration_issue(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    has_entry: bool,
    integration: Mock | IntegrationNotFound,
    has_issue: bool,
) -> None:
    """Test the issue is only there while the built-in integration is in use."""
    ir.async_create_issue(
        hass,
        DOMAIN,
        ISSUE_ID,
        is_fixable=True,
        severity=ir.IssueSeverity.WARNING,
        translation_key="moved_integration",
        translation_placeholders={"name": "Sun"},
    )
    if has_entry:
        MockConfigEntry(domain=MOVED_DOMAIN).add_to_hass(hass)

    with patch(
        "homeassistant.components.marketplace.moved.async_get_integration",
        side_effect=[integration],
    ):
        await async_update_moved_integration_issues(hass)

    assert (issue_registry.async_get_issue(DOMAIN, ISSUE_ID) is not None) is has_issue


@pytest.mark.usefixtures("moved_issue")
async def test_moved_integration_fix_flow(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    issue_registry: ir.IssueRegistry,
    mock_install: AsyncMock,
) -> None:
    """Test the repair installs the pinned version."""
    client = await hass_client()

    data = await start_repair_fix_flow(client, DOMAIN, ISSUE_ID)
    assert data["step_id"] == "confirm"
    assert data["description_placeholders"] == {
        "domain": MOVED_DOMAIN,
        "repository": "test/test",
        "version": VERSION,
    }

    data = await process_repair_fix_flow(client, data["flow_id"])

    assert data["type"] == "create_entry"
    mock_install.assert_awaited_once_with(ref=VERSION, confirm_replace_built_in=True)
    assert issue_registry.async_get_issue(DOMAIN, ISSUE_ID) is None


async def test_moved_integration_issue_needs_marketplace(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the issue is only offered while the Marketplace is set up."""
    MockConfigEntry(domain=MOVED_DOMAIN).add_to_hass(hass)
    ir.async_create_issue(
        hass,
        DOMAIN,
        ISSUE_ID,
        is_fixable=True,
        severity=ir.IssueSeverity.WARNING,
        translation_key="moved_integration",
        translation_placeholders={"name": "Sun"},
    )

    # Without an entry the Marketplace offers itself, it is not set up yet
    with patch("homeassistant.components.marketplace.discovery_flow.async_create_flow"):
        assert await async_setup_component(hass, DOMAIN, {})
    assert issue_registry.async_get_issue(DOMAIN, ISSUE_ID) is None

    await setup_integration(hass, mock_config_entry)
    assert issue_registry.async_get_issue(DOMAIN, ISSUE_ID) is not None


@pytest.mark.usefixtures("moved_issue", "repository")
async def test_moved_integration_install_failed(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_install: AsyncMock,
) -> None:
    """Test a failed install keeps the built-in integration."""
    mock_install.side_effect = MarketplaceError("failed")
    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, ISSUE_ID)

    data = await process_repair_fix_flow(client, data["flow_id"])

    assert data["type"] == "abort"
    assert data["reason"] == "install_failed"


@pytest.mark.usefixtures("moved_issue")
@pytest.mark.parametrize(
    ("domain", "full_name", "reason"),
    [
        pytest.param(
            MOVED_DOMAIN, "other/repository", "repository_not_found", id="unlisted"
        ),
        pytest.param("other", "test/test", "domain_mismatch", id="other_domain"),
    ],
)
async def test_moved_integration_fix_flow_abort(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    repository: Repository,
    mock_install: AsyncMock,
    domain: str,
    full_name: str,
    reason: str,
) -> None:
    """Test the repair aborts before it installs anything."""
    repository.data.domain = domain
    repository.marketplace.repositories.rename(repository, full_name)
    client = await hass_client()

    data = await start_repair_fix_flow(client, DOMAIN, ISSUE_ID)

    assert data["type"] == "abort"
    assert data["reason"] == reason
    mock_install.assert_not_awaited()


@pytest.mark.usefixtures("moved_issue")
@pytest.mark.parametrize("warning_accepted", [None])
async def test_moved_integration_fix_flow_warning_not_accepted(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_install: AsyncMock,
) -> None:
    """Test the repair aborts until the user accepted the Marketplace warning."""
    client = await hass_client()

    data = await start_repair_fix_flow(client, DOMAIN, ISSUE_ID)

    assert data["type"] == "abort"
    assert data["reason"] == "warning_not_accepted"
    mock_install.assert_not_awaited()


@pytest.mark.usefixtures("moved_issue")
async def test_moved_integration_fix_flow_not_loaded(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    marketplace: MarketplaceManager,
) -> None:
    """Test the repair aborts while the Marketplace is not loaded."""
    assert marketplace.configuration.config_entry is not None
    assert await hass.config_entries.async_unload(
        marketplace.configuration.config_entry.entry_id
    )
    client = await hass_client()

    data = await start_repair_fix_flow(client, DOMAIN, ISSUE_ID)

    assert data["type"] == "abort"
    assert data["reason"] == "not_loaded"


@pytest.mark.usefixtures("moved_issue")
async def test_moved_integration_fix_flow_disabled(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    marketplace: MarketplaceManager,
) -> None:
    """Test the repair aborts while the Marketplace is disabled."""
    marketplace.disable(DisabledReason.RATE_LIMIT)
    client = await hass_client()

    data = await start_repair_fix_flow(client, DOMAIN, ISSUE_ID)

    assert data["type"] == "abort"
    assert data["reason"] == "not_loaded"
