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
from homeassistant.components.marketplace.const import (
    DOMAIN,
    SIGNAL_REPOSITORY_INSTALLED,
)
from homeassistant.components.marketplace.enums import DisabledReason
from homeassistant.components.marketplace.exceptions import (
    GitHubAnonymousRateLimitError,
    MarketplaceError,
)
from homeassistant.components.marketplace.moved import (
    async_update_moved_integration_issues,
)
from homeassistant.components.marketplace.repositories.base import Repository
from homeassistant.config_entries import SOURCE_IGNORE, SOURCE_USER
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.dispatcher import (
    async_dispatcher_connect,
    async_dispatcher_send,
)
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
def default() -> bool:
    """Return if the catalog lists the repository."""
    return True


@pytest.fixture
def repository(mock_repository_integration: Repository, default: bool) -> Repository:
    """Return the repository of the moved integration."""
    mock_repository_integration.data.full_name = "test/test"
    mock_repository_integration.data.category = "integration"
    mock_repository_integration.data.domain = MOVED_DOMAIN
    mock_repository_integration.marketplace.repositories.register(
        mock_repository_integration, default=default
    )
    return mock_repository_integration


@pytest.fixture
def mock_install(repository: Repository) -> Generator[AsyncMock]:
    """Mock the install of the custom integration."""
    with patch.object(type(repository), "async_install_repository") as mock:
        yield mock


@pytest.fixture
async def moved_entry(hass: HomeAssistant) -> MockConfigEntry:
    """Return the config entry of the moved integration."""
    entry = MockConfigEntry(domain=MOVED_DOMAIN)
    entry.add_to_hass(hass)
    return entry


@pytest.fixture
async def moved_issue(
    hass: HomeAssistant, marketplace: MarketplaceManager, moved_entry: MockConfigEntry
) -> None:
    """Create the issue for the moved integration."""
    assert await async_setup_component(hass, "repairs", {})
    await async_update_moved_integration_issues(hass, _entry_id(marketplace))


def _entry_id(marketplace: MarketplaceManager) -> str:
    """Return the entry ID of the Marketplace."""
    assert marketplace.configuration.config_entry is not None
    return marketplace.configuration.config_entry.entry_id


def _mock_integration(built_in: bool) -> Mock:
    """Return the integration the loader finds for the moved domain."""
    integration = Mock(is_built_in=built_in)
    integration.name = "Sun"
    return integration


@pytest.mark.parametrize(
    ("sources", "integration", "has_issue"),
    [
        pytest.param(
            [SOURCE_USER], _mock_integration(True), True, id="built_in_with_entry"
        ),
        pytest.param([], _mock_integration(True), False, id="no_entry"),
        pytest.param(
            [SOURCE_IGNORE], _mock_integration(True), False, id="ignored_entry"
        ),
        pytest.param(
            [SOURCE_USER], _mock_integration(False), False, id="custom_installed"
        ),
        pytest.param(
            [SOURCE_USER],
            IntegrationNotFound(MOVED_DOMAIN),
            False,
            id="integration_removed",
        ),
    ],
)
async def test_moved_integration_issue(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    marketplace: MarketplaceManager,
    sources: list[str],
    integration: Mock | IntegrationNotFound,
    has_issue: bool,
) -> None:
    """Test the issue is only there while the built-in integration is in use."""
    ir.async_create_issue(
        hass,
        DOMAIN,
        ISSUE_ID,
        config_entry_id=_entry_id(marketplace),
        is_fixable=True,
        severity=ir.IssueSeverity.WARNING,
        translation_key="moved_integration",
        translation_placeholders={"name": "Sun"},
    )
    for source in sources:
        MockConfigEntry(domain=MOVED_DOMAIN, source=source).add_to_hass(hass)

    with patch(
        "homeassistant.components.marketplace.moved.async_get_integration",
        side_effect=[integration],
    ):
        await async_update_moved_integration_issues(hass, _entry_id(marketplace))

    assert (issue_registry.async_get_issue(DOMAIN, ISSUE_ID) is not None) is has_issue


@pytest.mark.usefixtures("moved_entry")
async def test_moved_integration_issue_installed_not_loaded(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    marketplace: MarketplaceManager,
    repository: Repository,
) -> None:
    """Test there is no issue once the custom integration is installed."""
    repository.data.installed = True

    # The loader still finds the built-in one until a restart
    with patch(
        "homeassistant.components.marketplace.moved.async_get_integration",
        return_value=_mock_integration(True),
    ):
        await async_update_moved_integration_issues(hass, _entry_id(marketplace))

    assert issue_registry.async_get_issue(DOMAIN, ISSUE_ID) is None


@pytest.mark.usefixtures("moved_issue")
async def test_moved_integration_issue_follows_entries(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    moved_entry: MockConfigEntry,
) -> None:
    """Test the issue goes with the last config entry of the moved integration."""
    assert issue_registry.async_get_issue(DOMAIN, ISSUE_ID) is not None

    await hass.config_entries.async_remove(moved_entry.entry_id)
    await hass.async_block_till_done()

    assert issue_registry.async_get_issue(DOMAIN, ISSUE_ID) is None


@pytest.mark.usefixtures("moved_issue")
@pytest.mark.parametrize(
    ("full_name", "has_issue"),
    [
        pytest.param("test/test", False, id="moved_repository"),
        pytest.param("other/other", True, id="other_repository"),
    ],
)
async def test_moved_integration_issue_follows_installs(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    repository: Repository,
    full_name: str,
    has_issue: bool,
) -> None:
    """Test the issue goes when the custom integration is installed elsewhere."""
    assert issue_registry.async_get_issue(DOMAIN, ISSUE_ID) is not None
    repository.data.installed = True
    repository.data.full_name = full_name

    async_dispatcher_send(hass, SIGNAL_REPOSITORY_INSTALLED, repository)
    await hass.async_block_till_done()

    assert (issue_registry.async_get_issue(DOMAIN, ISSUE_ID) is not None) is has_issue


@pytest.mark.usefixtures("moved_entry")
async def test_moved_integration_issue_follows_marketplace(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the issue comes and goes with the Marketplace."""
    await setup_integration(hass, mock_config_entry)
    assert issue_registry.async_get_issue(DOMAIN, ISSUE_ID) is not None

    await hass.config_entries.async_remove(mock_config_entry.entry_id)

    assert issue_registry.async_get_issue(DOMAIN, ISSUE_ID) is None


@pytest.mark.usefixtures("moved_issue")
async def test_moved_integration_fix_flow(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    issue_registry: ir.IssueRegistry,
    repository: Repository,
    mock_install: AsyncMock,
) -> None:
    """Test the repair installs the pinned version."""
    installed = Mock()
    async_dispatcher_connect(hass, SIGNAL_REPOSITORY_INSTALLED, installed)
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
    # The dispatcher runs the mock listener in the executor
    await hass.async_block_till_done()
    installed.assert_called_once_with(repository)
    assert issue_registry.async_get_issue(DOMAIN, ISSUE_ID) is None


@pytest.mark.usefixtures("moved_issue")
async def test_moved_integration_fix_flow_entry_removed(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    moved_entry: MockConfigEntry,
    mock_install: AsyncMock,
) -> None:
    """Test the repair does not install after the last entry is removed."""
    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, ISSUE_ID)
    assert data["step_id"] == "confirm"

    await hass.config_entries.async_remove(moved_entry.entry_id)
    data = await process_repair_fix_flow(client, data["flow_id"])

    assert data["type"] == "abort"
    assert data["reason"] == "no_config_entries"
    mock_install.assert_not_awaited()


@pytest.mark.usefixtures("moved_issue")
@pytest.mark.parametrize(
    ("side_effect", "reason"),
    [
        pytest.param(GitHubAnonymousRateLimitError(), "rate_limited", id="rate_limit"),
        pytest.param(MarketplaceError(), "install_failed", id="failed"),
    ],
)
async def test_moved_integration_install_failed(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    repository: Repository,
    mock_install: AsyncMock,
    side_effect: MarketplaceError,
    reason: str,
) -> None:
    """Test a failed install keeps the built-in integration."""
    mock_install.side_effect = side_effect
    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, ISSUE_ID)

    with patch.object(type(repository), "uninstall") as mock_uninstall:
        data = await process_repair_fix_flow(client, data["flow_id"])

    assert data["type"] == "abort"
    assert data["reason"] == reason
    mock_uninstall.assert_not_awaited()


@pytest.mark.usefixtures("moved_issue")
async def test_moved_integration_partial_install_removed(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    issue_registry: ir.IssueRegistry,
    repository: Repository,
    mock_install: AsyncMock,
) -> None:
    """Test files a failed install wrote are removed, they would load later."""
    restart_issue_id = f"restart_required_{repository.data.id}_uninstall"

    async def install(**kwargs: str | bool) -> None:
        repository.data.installed = True
        raise MarketplaceError

    async def uninstall() -> None:
        repository.pending_restart = True
        ir.async_create_issue(
            hass,
            DOMAIN,
            restart_issue_id,
            is_fixable=True,
            severity=ir.IssueSeverity.WARNING,
            translation_key="restart_required_uninstall",
            translation_placeholders={"name": "Sun"},
        )

    mock_install.side_effect = install
    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, ISSUE_ID)

    with patch.object(
        type(repository), "uninstall", side_effect=uninstall
    ) as mock_uninstall:
        data = await process_repair_fix_flow(client, data["flow_id"])

    assert data["reason"] == "install_failed"
    mock_uninstall.assert_awaited_once()
    assert issue_registry.async_get_issue(DOMAIN, restart_issue_id) is None
    assert repository.pending_restart is False


@pytest.mark.usefixtures("moved_issue")
async def test_moved_integration_partial_install_not_removed(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    repository: Repository,
    mock_install: AsyncMock,
) -> None:
    """Test a failed removal of a partial install still aborts the repair."""

    async def install(**kwargs: str | bool) -> None:
        repository.data.installed = True
        raise MarketplaceError

    mock_install.side_effect = install
    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, ISSUE_ID)

    with patch.object(
        type(repository), "uninstall", side_effect=MarketplaceError
    ) as mock_uninstall:
        data = await process_repair_fix_flow(client, data["flow_id"])

    assert data["reason"] == "install_failed"
    mock_uninstall.assert_awaited_once()


@pytest.mark.usefixtures("moved_issue")
@pytest.mark.parametrize(
    ("domain", "full_name", "default", "reason"),
    [
        pytest.param(
            MOVED_DOMAIN,
            "other/repository",
            True,
            "repository_not_found",
            id="not_registered",
        ),
        pytest.param(
            MOVED_DOMAIN, "test/test", False, "repository_not_found", id="not_listed"
        ),
        pytest.param("other", "test/test", True, "domain_mismatch", id="other_domain"),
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
async def test_moved_integration_fix_flow_removed_repository(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    repository: Repository,
    mock_install: AsyncMock,
) -> None:
    """Test the repair does not install a repository the catalog removed."""
    repository.marketplace.repositories.removed_repository(repository.data.full_name)
    client = await hass_client()

    data = await start_repair_fix_flow(client, DOMAIN, ISSUE_ID)

    assert data["type"] == "abort"
    assert data["reason"] == "repository_not_found"
    mock_install.assert_not_awaited()


@pytest.mark.usefixtures("moved_issue")
async def test_moved_integration_fix_flow_already_installed(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    issue_registry: ir.IssueRegistry,
    repository: Repository,
    mock_install: AsyncMock,
) -> None:
    """Test the repair finishes without a reinstall, it could downgrade."""
    repository.data.installed = True
    client = await hass_client()

    data = await start_repair_fix_flow(client, DOMAIN, ISSUE_ID)

    assert data["type"] == "create_entry"
    mock_install.assert_not_awaited()
    assert issue_registry.async_get_issue(DOMAIN, ISSUE_ID) is None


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
    assert await hass.config_entries.async_unload(_entry_id(marketplace))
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
