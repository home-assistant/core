"""Tests for the Marketplace repairs."""

import asyncio
import os
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_load_json_object_fixture,
    async_mock_service,
)
from pytest_homeassistant.components.repairs import (
    process_repair_fix_flow,
    start_repair_fix_flow,
)
from pytest_homeassistant.typing import ClientSessionGenerator

from homeassistant.components.marketplace.base import MarketplaceManager
from homeassistant.components.marketplace.const import DOMAIN, STORAGE_VERSION
from homeassistant.components.marketplace.critical import (
    async_create_critical_repository_issue,
)
from homeassistant.components.marketplace.duplicates import (
    async_check_duplicate_installs,
)
from homeassistant.components.marketplace.exceptions import (
    GitHubAnonymousRateLimitError,
    GitHubRateLimitError,
    MarketplaceError,
    NotModifiedError,
    RepositoryBusyError,
)
from homeassistant.components.marketplace.repairs import async_create_fix_flow
from homeassistant.components.marketplace.repositories.integration import (
    IntegrationRepository,
)
from homeassistant.components.marketplace.utils.storage import (
    async_load_from_storage,
    async_save_to_storage,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from homeassistant.setup import async_setup_component

from . import create_install_folders, get_marketplace, setup_integration
from .const import REPOSITORY_INTEGRATION, REPOSITORY_INTEGRATION_ID

ISSUE_ID = f"restart_required_{REPOSITORY_INTEGRATION_ID}_1.0.0"


async def test_restart_required_fix_flow(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    issue_registry: ir.IssueRegistry,
    marketplace: MarketplaceManager,
) -> None:
    """Test restarting Home Assistant from the repair."""
    assert await async_setup_component(hass, "repairs", {})
    restarts = async_mock_service(hass, "homeassistant", "restart")

    ir.async_create_issue(
        hass,
        DOMAIN,
        ISSUE_ID,
        is_fixable=True,
        severity=ir.IssueSeverity.WARNING,
        translation_key="restart_required",
        translation_placeholders={"name": "Basic integration"},
    )

    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, ISSUE_ID)

    assert data["step_id"] == "confirm_restart"
    assert data["description_placeholders"] == {"name": "Basic integration"}

    data = await process_repair_fix_flow(client, data["flow_id"])

    assert data["type"] == "create_entry"
    assert data["description_placeholders"] == {"name": "Basic integration"}
    assert len(restarts) == 1
    assert issue_registry.async_get_issue(DOMAIN, ISSUE_ID) is None


async def test_restart_required_fix_flow_for_an_unknown_repository(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    marketplace: MarketplaceManager,
) -> None:
    """Test the repair of a repository the Marketplace no longer knows."""
    assert await async_setup_component(hass, "repairs", {})
    issue_id = "restart_required_0_1.0.0"

    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        is_fixable=True,
        severity=ir.IssueSeverity.WARNING,
        translation_key="restart_required",
        translation_placeholders={"name": "Unknown integration"},
    )

    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, issue_id)

    assert data["step_id"] == "confirm_restart"
    assert data["description_placeholders"] == {"name": "Unknown integration"}


async def test_restart_required_fix_flow_while_unloaded(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    marketplace: MarketplaceManager,
) -> None:
    """Test the repair still opens when the Marketplace is not loaded."""
    assert await async_setup_component(hass, "repairs", {})
    ir.async_create_issue(
        hass,
        DOMAIN,
        ISSUE_ID,
        is_fixable=True,
        severity=ir.IssueSeverity.WARNING,
        translation_key="restart_required",
        translation_placeholders={"name": "Basic integration"},
    )
    assert marketplace.configuration.config_entry is not None
    assert await hass.config_entries.async_unload(
        marketplace.configuration.config_entry.entry_id
    )

    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, ISSUE_ID)

    assert data["step_id"] == "confirm_restart"
    assert data["description_placeholders"] == {"name": "Basic integration"}


async def test_removal_the_catalog_takes_back(
    hass: HomeAssistant,
    marketplace: MarketplaceManager,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test a repository back in the catalog is no longer held as removed."""
    repository = marketplace.repositories.get_by_id(REPOSITORY_INTEGRATION_ID)
    repository.data.installed = True
    removal = {
        "repository": REPOSITORY_INTEGRATION,
        "removal_type": "remove",
        "reason": "Not maintained",
    }

    with (
        patch.object(
            marketplace.data_client,
            "async_get_removed",
            side_effect=[[removal], []],
        ),
        patch.object(marketplace.data, "async_write"),
    ):
        await marketplace.async_handle_removed_repositories()
        assert marketplace.repositories.is_removed(REPOSITORY_INTEGRATION)
        assert issue_registry.async_get_issue(
            DOMAIN, f"removed_{REPOSITORY_INTEGRATION_ID}"
        )

        await marketplace.async_handle_removed_repositories()

    assert not marketplace.repositories.is_removed(REPOSITORY_INTEGRATION)
    assert not issue_registry.async_get_issue(
        DOMAIN, f"removed_{REPOSITORY_INTEGRATION_ID}"
    )


async def test_removed_repository_issue_removed_with_the_entry(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test the issue of a removed repository goes away with the entry."""
    await setup_integration(hass, mock_config_entry)
    marketplace = get_marketplace(hass)
    marketplace.repositories.get_by_id(REPOSITORY_INTEGRATION_ID).data.installed = True
    removal = {"repository": REPOSITORY_INTEGRATION, "removal_type": "remove"}

    with (
        patch.object(
            marketplace.data_client, "async_get_removed", return_value=[removal]
        ),
        patch.object(marketplace.data, "async_write"),
    ):
        await marketplace.async_handle_removed_repositories()

    issue = issue_registry.async_get_issue(
        DOMAIN, f"removed_{REPOSITORY_INTEGRATION_ID}"
    )
    assert issue is not None
    assert issue.config_entry_id == mock_config_entry.entry_id

    await hass.config_entries.async_remove(mock_config_entry.entry_id)

    assert not issue_registry.async_get_issue(
        DOMAIN, f"removed_{REPOSITORY_INTEGRATION_ID}"
    )


async def test_critical_removal_stays_when_the_removals_change(
    marketplace: MarketplaceManager,
) -> None:
    """Test a critical removal is not forgotten, it comes from its own feed."""
    marketplace.repositories.removed_repository(
        REPOSITORY_INTEGRATION
    ).removal_type = "critical"

    with patch.object(marketplace.data_client, "async_get_removed", return_value=[]):
        await marketplace.async_handle_removed_repositories()

    assert marketplace.repositories.is_removed(REPOSITORY_INTEGRATION)


@pytest.mark.parametrize(
    ("feed", "method", "handler"),
    [
        pytest.param(
            "removed",
            "async_get_removed",
            "async_handle_removed_repositories",
            id="removed",
        ),
        pytest.param(
            "critical",
            "async_get_critical",
            "async_handle_critical_repositories",
            id="critical",
        ),
    ],
)
async def test_feed_that_can_not_be_reached_is_told_once(
    marketplace: MarketplaceManager,
    caplog: pytest.LogCaptureFixture,
    feed: str,
    method: str,
    handler: str,
) -> None:
    """Test a feed that fails is logged once and once back, never as empty."""
    with (
        patch.object(
            marketplace.data_client,
            method,
            side_effect=MarketplaceError("no route to host"),
        ),
        patch.object(marketplace.data, "async_write"),
    ):
        # Once to go away, once more that is not news anymore
        for _ in range(2):
            await getattr(marketplace, handler)()

    assert marketplace.unreachable_feeds == {feed}
    assert "No critical repositories" not in caplog.text

    with (
        patch.object(marketplace.data_client, method, return_value=[]),
        patch.object(marketplace.data, "async_write"),
    ):
        await getattr(marketplace, handler)()

    assert not marketplace.unreachable_feeds
    assert [
        record.getMessage()
        for record in caplog.records
        if record.levelname == "INFO" and f"{feed} feed" in record.getMessage()
    ] == [
        f"The {feed} feed can not be reached: no route to host",
        f"The {feed} feed can be reached again",
    ]


async def test_no_fix_flow_for_other_issues(hass: HomeAssistant) -> None:
    """Test that only the restart issue is fixable."""
    assert await async_create_fix_flow(hass, "removed_1296269", None) is None


CRITICAL_REPOSITORY = {
    "repository": REPOSITORY_INTEGRATION,
    "reason": "It removes your configuration",
    "link": "https://github.com/hacs/default/issues/1",
}
CRITICAL_ISSUE_ID = f"critical_repository_{REPOSITORY_INTEGRATION}"


async def test_critical_repository_removal_creates_an_issue(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    marketplace: MarketplaceManager,
) -> None:
    """Test a repository removed for being critical is explained in a repair."""
    repository = marketplace.repositories.get_by_full_name(REPOSITORY_INTEGRATION)
    repository.data.installed = True

    with (
        patch.object(
            marketplace.data_client,
            "async_get_critical",
            return_value=[CRITICAL_REPOSITORY],
        ),
        patch.object(repository, "uninstall") as uninstall,
        patch.object(hass, "async_stop") as stop,
    ):
        await marketplace.async_handle_critical_repositories()
        await hass.async_block_till_done()

    uninstall.assert_called_once()
    stop.assert_called_once_with(100)

    issue = issue_registry.async_get_issue(DOMAIN, CRITICAL_ISSUE_ID)
    assert issue is not None
    assert issue.is_persistent
    assert issue.is_fixable
    assert issue.severity is ir.IssueSeverity.CRITICAL
    assert issue.learn_more_url == CRITICAL_REPOSITORY["link"]
    assert issue.translation_placeholders == {
        "repository": REPOSITORY_INTEGRATION,
        "reason": CRITICAL_REPOSITORY["reason"],
    }
    assert not hass.states.async_all("persistent_notification")


@pytest.mark.parametrize(
    ("acknowledged", "has_issue"),
    [
        pytest.param(False, True, id="not_acknowledged"),
        pytest.param(True, False, id="acknowledged"),
    ],
)
async def test_stored_critical_repository_creates_an_issue_at_startup(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    issue_registry: ir.IssueRegistry,
    mock_config_entry: MockConfigEntry,
    acknowledged: bool,
    has_issue: bool,
) -> None:
    """Test a removal nobody confirmed yet, like one HACS made, gets its repair."""
    hass_storage[f"{DOMAIN}.critical"] = {
        "version": STORAGE_VERSION,
        "data": [CRITICAL_REPOSITORY | {"acknowledged": acknowledged}],
    }

    await setup_integration(hass, mock_config_entry)

    assert (
        issue_registry.async_get_issue(DOMAIN, CRITICAL_ISSUE_ID) is not None
    ) is has_issue
    assert not hass.states.async_all("persistent_notification")


async def test_critical_repository_fix_flow(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    issue_registry: ir.IssueRegistry,
    marketplace: MarketplaceManager,
) -> None:
    """Test confirming the repair acknowledges the removal."""
    assert await async_setup_component(hass, "repairs", {})
    await async_save_to_storage(
        hass, "critical", [CRITICAL_REPOSITORY | {"acknowledged": False}]
    )
    async_create_critical_repository_issue(hass, CRITICAL_REPOSITORY)

    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, CRITICAL_ISSUE_ID)

    assert data["step_id"] == "confirm"
    assert data["description_placeholders"] == {
        "repository": REPOSITORY_INTEGRATION,
        "reason": CRITICAL_REPOSITORY["reason"],
    }

    data = await process_repair_fix_flow(client, data["flow_id"])

    assert data["type"] == "create_entry"
    assert issue_registry.async_get_issue(DOMAIN, CRITICAL_ISSUE_ID) is None
    assert await async_load_from_storage(hass, "critical") == [
        CRITICAL_REPOSITORY | {"acknowledged": True}
    ]


async def test_critical_repository_check_keeps_it_unacknowledged(
    hass: HomeAssistant, marketplace: MarketplaceManager
) -> None:
    """Test the next check of the catalog does not confirm a removal for the user."""
    await async_save_to_storage(
        hass, "critical", [CRITICAL_REPOSITORY | {"acknowledged": False}]
    )

    with patch.object(
        marketplace.data_client,
        "async_get_critical",
        return_value=[CRITICAL_REPOSITORY],
    ):
        await marketplace.async_handle_critical_repositories()

    assert await async_load_from_storage(hass, "critical") == [
        CRITICAL_REPOSITORY | {"acknowledged": False}
    ]


async def test_critical_repository_that_can_not_be_removed_is_tried_again(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    marketplace: MarketplaceManager,
) -> None:
    """Test a failed removal is not recorded as done, the next check retries it."""
    repository = marketplace.repositories.get_by_full_name(REPOSITORY_INTEGRATION)
    repository.data.installed = True

    # The feed did not change, the catalog answers the second check with a 304
    with (
        patch.object(
            marketplace.data_client,
            "async_get_critical",
            side_effect=[[CRITICAL_REPOSITORY], NotModifiedError],
        ),
        patch.object(
            repository, "uninstall", side_effect=MarketplaceError("Disk is gone")
        ) as uninstall,
        patch.object(hass, "async_stop") as stop,
    ):
        await marketplace.async_handle_critical_repositories()
        await marketplace.async_handle_critical_repositories()
        await hass.async_block_till_done()

    assert uninstall.call_count == 2
    stop.assert_not_called()
    assert marketplace.repositories.get_by_full_name(REPOSITORY_INTEGRATION)
    assert issue_registry.async_get_issue(DOMAIN, CRITICAL_ISSUE_ID) is None
    assert not await async_load_from_storage(hass, "critical")


async def test_critical_repository_waits_for_its_install(
    hass: HomeAssistant, marketplace: MarketplaceManager
) -> None:
    """Test a critical repository being installed is removed once that is done."""
    repository = marketplace.repositories.get_by_full_name(REPOSITORY_INTEGRATION)
    repository.data.installed = True
    started = asyncio.Event()
    release = asyncio.Event()

    async def slow_install(*args: Any, **kwargs: Any) -> None:
        started.set()
        await release.wait()

    with (
        patch.object(repository, "_async_install_catalog_version", slow_install),
        patch.object(repository, "_async_uninstall") as uninstall,
        patch.object(
            marketplace.data_client,
            "async_get_critical",
            return_value=[CRITICAL_REPOSITORY],
        ),
        patch.object(hass, "async_stop"),
    ):
        install = asyncio.create_task(repository.async_install_repository())
        await started.wait()

        critical = asyncio.create_task(marketplace.async_handle_critical_repositories())
        await asyncio.sleep(0)
        uninstall.assert_not_called()

        release.set()
        await install
        await critical

    uninstall.assert_called_once()


FORK_ID = "9001"


async def test_stored_duplicate_installs_create_an_issue_at_startup(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    issue_registry: ir.IssueRegistry,
    mock_config_entry: MockConfigEntry,
    config_dir: Path,
) -> None:
    """Test two stored installs of one domain get their repair at startup."""
    repositories = await async_load_json_object_fixture(
        hass, "stored_repositories.json", DOMAIN
    )
    repositories[FORK_ID] = repositories[REPOSITORY_INTEGRATION_ID] | {
        "full_name": "fork/integration-basic"
    }
    hass_storage[f"{DOMAIN}.repositories"] = {
        "version": STORAGE_VERSION,
        "data": repositories,
    }
    create_install_folders(config_dir, repositories)
    domain = repositories[FORK_ID]["domain"]

    await setup_integration(hass, mock_config_entry)

    issue = issue_registry.async_get_issue(DOMAIN, f"duplicate_install_{domain}")
    assert issue is not None
    assert issue.is_fixable
    assert issue.data == {"domain": domain}


def _install_twice(marketplace: MarketplaceManager) -> tuple[Any, Any]:
    """Store two installed repositories for the domain of the integration."""
    repository = marketplace.repositories.get_by_id(REPOSITORY_INTEGRATION_ID)
    repository.data.installed = True
    fork = IntegrationRepository(marketplace, "fork/integration-basic")
    fork.data.id = FORK_ID
    fork.data.domain = repository.data.domain
    fork.data.installed = True
    fork.data.installed_version = "2.0.0"
    marketplace.repositories.register(fork)
    async_check_duplicate_installs(marketplace)
    return repository, fork


async def test_duplicate_installs_create_an_issue(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    marketplace: MarketplaceManager,
) -> None:
    """Test two installed repositories for one domain are left to the user."""
    async_check_duplicate_installs(marketplace)
    assert not [
        issue_id
        for _, issue_id in issue_registry.issues
        if issue_id.startswith("duplicate_install_")
    ]

    repository, fork = _install_twice(marketplace)
    domain = repository.data.domain

    issue = issue_registry.async_get_issue(DOMAIN, f"duplicate_install_{domain}")
    assert issue is not None
    assert issue.is_fixable
    assert issue.config_entry_id == marketplace.configuration.config_entry.entry_id
    assert issue.data == {"domain": domain}
    assert issue.translation_placeholders == {"domain": domain}

    # Solved another way, the issue goes with the next check
    fork.data.installed = False
    async_check_duplicate_installs(marketplace)
    assert issue_registry.async_get_issue(DOMAIN, f"duplicate_install_{domain}") is None


async def test_duplicate_install_fix_flow(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    issue_registry: ir.IssueRegistry,
    marketplace: MarketplaceManager,
) -> None:
    """Test the kept repository is installed again and the others forgotten.

    The config entry of the domain stays, the files it runs after the restart
    are those of the kept repository.
    """
    assert await async_setup_component(hass, "repairs", {})
    restarts = async_mock_service(hass, "homeassistant", "restart")
    repository, fork = _install_twice(marketplace)
    domain = repository.data.domain
    issue_id = f"duplicate_install_{domain}"
    entry = MockConfigEntry(domain=domain)
    entry.add_to_hass(hass)
    # From an install of the other repository earlier in this run
    fork.async_require_restart()
    fork_restart_issue = f"restart_required_{FORK_ID}_{fork.ref}"
    assert issue_registry.async_get_issue(DOMAIN, fork_restart_issue) is not None
    manifest = hass.config.path("custom_components", domain, "manifest.json")

    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, issue_id)
    assert data["step_id"] == "select"
    assert [
        option["value"]
        for option in data["data_schema"][0]["selector"]["select"]["options"]
    ] == [FORK_ID, REPOSITORY_INTEGRATION_ID]

    # The loader ran the code of the domain, a restart is what replaces it
    with patch.object(IntegrationRepository, "_known_to_the_loader", return_value=True):
        data = await process_repair_fix_flow(
            client, data["flow_id"], {"repository": REPOSITORY_INTEGRATION_ID}
        )

    assert data["step_id"] == "restart"
    assert data["description_placeholders"] == {
        "domain": domain,
        "repository": REPOSITORY_INTEGRATION,
    }
    assert await hass.async_add_executor_job(os.path.isfile, manifest)
    assert repository.data.installed is True
    assert repository.data.installed_version is not None
    assert fork.data.installed is False
    assert fork.data.installed_version is None
    assert issue_registry.async_get_issue(DOMAIN, fork_restart_issue) is None
    assert hass.config_entries.async_get_entry(entry.entry_id) is entry
    assert not restarts
    # Solved, the issue is gone also when the dialog is closed here
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None

    data = await process_repair_fix_flow(client, data["flow_id"])
    assert data["type"] == "create_entry"
    assert len(restarts) == 1
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


@pytest.mark.parametrize(
    ("exception", "error", "refs"),
    [
        # The version stored as installed first, then the newest one
        pytest.param(
            MarketplaceError("no network"),
            "install_failed",
            ["2.0.0", None],
            id="failed",
        ),
        # The backup it left is put back at the next start, nothing more is written
        pytest.param(
            MarketplaceError(
                translation_domain=DOMAIN,
                translation_key="backup_cleanup_failed",
                translation_placeholders={"error": "boom"},
            ),
            "install_failed",
            ["2.0.0"],
            id="backup_cleanup_failed",
        ),
        pytest.param(
            GitHubAnonymousRateLimitError(), "rate_limited", ["2.0.0"], id="rate_limit"
        ),
        # With a GitHub connection too, the newest version is not what was asked for
        pytest.param(
            GitHubRateLimitError(),
            "rate_limited",
            ["2.0.0"],
            id="rate_limit_with_a_connection",
        ),
        # The repository lookup of a connected account raises it this way
        pytest.param(
            MarketplaceError(translation_domain=DOMAIN, translation_key="rate_limited"),
            "install_failed",
            ["2.0.0"],
            id="rate_limit_without_its_class",
        ),
        pytest.param(RepositoryBusyError("a/b"), "busy", ["2.0.0"], id="busy"),
    ],
)
async def test_duplicate_install_fix_flow_changes_nothing_when_the_install_fails(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    issue_registry: ir.IssueRegistry,
    marketplace: MarketplaceManager,
    exception: MarketplaceError,
    error: str,
    refs: list[str | None],
) -> None:
    """Test a failed install leaves every repository installed, to try again."""
    assert await async_setup_component(hass, "repairs", {})
    repository, fork = _install_twice(marketplace)
    issue_id = f"duplicate_install_{repository.data.domain}"

    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, issue_id)
    with patch.object(
        IntegrationRepository, "async_install_repository", side_effect=exception
    ) as install:
        data = await process_repair_fix_flow(
            client, data["flow_id"], {"repository": FORK_ID}
        )

    assert [call.kwargs for call in install.call_args_list] == [
        {"ref": ref} for ref in refs
    ]
    assert data["step_id"] == "select"
    assert data["errors"] == {"base": error}
    assert repository.data.installed is True
    assert fork.data.installed is True
    assert fork.data.installed_version == "2.0.0"
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is not None


async def test_duplicate_install_fix_flow_when_already_resolved(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    issue_registry: ir.IssueRegistry,
    marketplace: MarketplaceManager,
) -> None:
    """Test the flow has nothing to do once one repository is left."""
    assert await async_setup_component(hass, "repairs", {})
    repository, fork = _install_twice(marketplace)
    issue_id = f"duplicate_install_{repository.data.domain}"
    fork.data.installed = False

    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, issue_id)

    assert data["type"] == "abort"
    assert data["reason"] == "already_resolved"
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


async def test_duplicate_install_fix_flow_keeps_the_others_installed_meanwhile(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    issue_registry: ir.IssueRegistry,
    marketplace: MarketplaceManager,
) -> None:
    """Test the other repositories stay installed until the install is done.

    Only the ownership check lets go of the domain while it is repaired, so
    what is stored meanwhile and a second flow both still see the duplicates.
    """
    assert await async_setup_component(hass, "repairs", {})
    repository, fork = _install_twice(marketplace)
    domain = repository.data.domain
    issue_id = f"duplicate_install_{domain}"
    seen: list[tuple[bool, bool]] = []

    client = await hass_client()
    first = await start_repair_fix_flow(client, DOMAIN, issue_id)
    second = await start_repair_fix_flow(client, DOMAIN, issue_id)

    async def _install(*args: Any, **kwargs: Any) -> None:
        """Look at the state while the install of the kept repository runs."""
        seen.append((fork.data.installed, domain in marketplace.domains_in_repair))
        # The check an install makes passes for the domain being repaired
        await repository.async_pre_install()
        data = await process_repair_fix_flow(
            client, second["flow_id"], {"repository": FORK_ID}
        )
        assert data["step_id"] == "select"
        assert data["errors"] == {"base": "busy"}
        assert issue_registry.async_get_issue(DOMAIN, issue_id) is not None
        # One more repository is installed for the domain during the repair
        late.data.installed = True

    late = IntegrationRepository(marketplace, "late/integration-basic")
    late.data.id = "9002"
    late.data.domain = domain
    marketplace.repositories.register(late)

    with patch.object(
        IntegrationRepository, "async_install_repository", side_effect=_install
    ):
        data = await process_repair_fix_flow(
            client, first["flow_id"], {"repository": REPOSITORY_INTEGRATION_ID}
        )

    assert data["type"] == "create_entry"
    assert seen == [(True, True)]
    assert not marketplace.domains_in_repair
    assert fork.data.installed is False
    # The repositories are read again after the install, none is left over
    assert late.data.installed is False
    assert repository.data.installed is True

    # Outside of the repair, the domain belongs to the repository that has it
    with pytest.raises(MarketplaceError) as exc_info:
        await fork.async_pre_install()
    assert exc_info.value.translation_key == "integration_owned"


async def test_duplicate_install_fix_flow_when_a_step_after_the_files_fails(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    issue_registry: ir.IssueRegistry,
    marketplace: MarketplaceManager,
) -> None:
    """Test an install that failed after writing its files counts as done.

    The files of the kept repository are in place, it is not installed a
    second time and the flow asks for the restart that loads them.
    """
    assert await async_setup_component(hass, "repairs", {})
    repository, fork = _install_twice(marketplace)
    issue_id = f"duplicate_install_{repository.data.domain}"

    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, issue_id)
    with patch.object(
        IntegrationRepository,
        "async_install_repository",
        side_effect=MarketplaceError(
            translation_domain=DOMAIN,
            translation_key="post_install_failed",
            translation_placeholders={"error": "boom"},
        ),
    ) as install:
        data = await process_repair_fix_flow(
            client, data["flow_id"], {"repository": FORK_ID}
        )

    install.assert_awaited_once_with(ref="2.0.0")
    assert data["step_id"] == "restart"
    # The reminder to restart stays when the dialog is closed here
    restart_issue = issue_registry.async_get_issue(
        DOMAIN, f"restart_required_{FORK_ID}_{fork.ref}"
    )
    assert restart_issue is not None
    assert restart_issue.is_fixable
    assert fork.data.installed is True
    assert repository.data.installed is False


@pytest.mark.parametrize("warning_accepted", [None])
async def test_duplicate_install_fix_flow_needs_the_warning_accepted(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    issue_registry: ir.IssueRegistry,
    marketplace: MarketplaceManager,
) -> None:
    """Test the flow installs nothing before a user accepted the warning."""
    assert await async_setup_component(hass, "repairs", {})
    repository, fork = _install_twice(marketplace)
    issue_id = f"duplicate_install_{repository.data.domain}"

    client = await hass_client()
    with patch.object(IntegrationRepository, "async_install_repository") as install:
        data = await start_repair_fix_flow(client, DOMAIN, issue_id)

    assert data["type"] == "abort"
    assert data["reason"] == "warning_not_accepted"
    install.assert_not_called()
    assert repository.data.installed is True
    assert fork.data.installed is True
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is not None
