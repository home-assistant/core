"""Tests that what the Marketplace knows survives a reload or a restart."""

import asyncio
from datetime import timedelta
from typing import Any
from unittest.mock import AsyncMock, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant.typing import WebSocketGenerator

from homeassistant.components.marketplace.base import MarketplaceManager
from homeassistant.components.marketplace.const import DOMAIN
from homeassistant.components.marketplace.enums import RepositoryCategory
from homeassistant.components.marketplace.repositories.base import Repository
from homeassistant.components.marketplace.repositories.plugin import PluginRepository
from homeassistant.components.marketplace.repositories.theme import ThemeRepository
from homeassistant.components.marketplace.update import RepositoryUpdateEntity
from homeassistant.components.marketplace.utils.validate import (
    VALIDATE_FETCHED_V2_REPO_DATA,
)
from homeassistant.const import (
    EVENT_HOMEASSISTANT_START,
    EVENT_HOMEASSISTANT_STARTED,
    Platform,
)
from homeassistant.core import CoreState, HomeAssistant
from homeassistant.helpers import entity_registry as er, issue_registry as ir
from homeassistant.loader import IntegrationNotLoaded
from homeassistant.util import dt as dt_util

from . import get_marketplace
from .const import REPOSITORY_INTEGRATION_ID, REPOSITORY_PLUGIN_ID

CUSTOM_REPOSITORY = "hacs-test-org/integration-basic-custom"
# An update of code this run already runs, it waits for a restart
KNOWN_TO_THE_LOADER = (
    "homeassistant.components.marketplace.repositories.integration"
    ".async_get_loaded_integration"
)


async def _async_reload(hass: HomeAssistant, marketplace: MarketplaceManager) -> None:
    """Reload the config entry of the Marketplace."""
    assert marketplace.configuration.config_entry is not None
    assert await hass.config_entries.async_reload(
        marketplace.configuration.config_entry.entry_id
    )
    await hass.async_block_till_done()


async def test_added_custom_repository_survives_a_reload(
    hass: HomeAssistant, marketplace: MarketplaceManager
) -> None:
    """Test a custom repository added by hand is kept, even when not installed."""
    await marketplace.async_register_repository(
        CUSTOM_REPOSITORY, RepositoryCategory.INTEGRATION
    )
    assert marketplace.repositories.get_by_full_name(CUSTOM_REPOSITORY)
    await marketplace.data.async_write()

    await _async_reload(hass, marketplace)

    assert get_marketplace(hass).repositories.get_by_full_name(CUSTOM_REPOSITORY)


async def test_forgotten_custom_repository_is_gone_after_a_reload(
    hass: HomeAssistant,
    marketplace: MarketplaceManager,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Test a custom repository removed from the list stays removed."""
    await marketplace.async_register_repository(
        CUSTOM_REPOSITORY, RepositoryCategory.INTEGRATION
    )
    repository = marketplace.repositories.get_by_full_name(CUSTOM_REPOSITORY)

    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {"type": "marketplace/repositories/remove", "repository": repository.data.id}
    )
    assert (await client.receive_json())["success"]

    await _async_reload(hass, marketplace)

    assert (
        get_marketplace(hass).repositories.get_by_full_name(CUSTOM_REPOSITORY) is None
    )


@pytest.mark.parametrize("github_token", [None])
async def test_config_flow_flag_survives_a_reload(
    hass: HomeAssistant, marketplace: MarketplaceManager
) -> None:
    """Test an installed integration keeps knowing it is set up from the UI."""
    repository = marketplace.repositories.get_by_id(REPOSITORY_INTEGRATION_ID)
    await repository.async_install_repository()
    assert repository.data.config_flow

    await _async_reload(hass, marketplace)

    repository = get_marketplace(hass).repositories.get_by_id(REPOSITORY_INTEGRATION_ID)
    assert repository.data.installed
    assert repository.data.config_flow


async def test_pending_restart_survives_a_reload(
    hass: HomeAssistant, marketplace: MarketplaceManager
) -> None:
    """Test a reload does not pretend the installed code is loaded."""
    repository = marketplace.repositories.get_by_id(REPOSITORY_INTEGRATION_ID)
    with patch(KNOWN_TO_THE_LOADER):
        await repository.async_install_repository()
    assert repository.pending_restart

    await _async_reload(hass, marketplace)

    repository = get_marketplace(hass).repositories.get_by_id(REPOSITORY_INTEGRATION_ID)
    assert repository.pending_restart


async def test_dashboard_restart_repair_survives_update_after_reload(
    hass: HomeAssistant,
    marketplace: MarketplaceManager,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test a reload does not start serving a newly created www directory."""
    plugin = marketplace.repositories.get_by_id(REPOSITORY_PLUGIN_ID)
    await plugin.async_install_repository()
    issue_id = f"restart_required_{REPOSITORY_PLUGIN_ID}_{plugin.ref}"
    assert issue_registry.async_get_issue(DOMAIN, issue_id)

    await _async_reload(hass, marketplace)

    plugin = get_marketplace(hass).repositories.get_by_id(REPOSITORY_PLUGIN_ID)
    await plugin.async_install_repository(ref="2.0.0")
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None
    assert issue_registry.async_get_issue(
        DOMAIN, f"restart_required_{REPOSITORY_PLUGIN_ID}_{plugin.ref}"
    )


async def test_new_install_gets_its_pre_release_switch(
    hass: HomeAssistant,
    marketplace: MarketplaceManager,
    hass_ws_client: WebSocketGenerator,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a first install creates all of its entities right away."""
    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {"type": "marketplace/repository/install", "repository": REPOSITORY_PLUGIN_ID}
    )
    assert (await client.receive_json())["success"]
    await hass.async_block_till_done()

    assert entity_registry.async_get_entity_id(
        Platform.UPDATE, DOMAIN, REPOSITORY_PLUGIN_ID
    )
    assert entity_registry.async_get_entity_id(
        Platform.SWITCH, DOMAIN, REPOSITORY_PLUGIN_ID
    )


async def test_new_install_leaves_the_other_entities_alone(
    hass: HomeAssistant,
    marketplace: MarketplaceManager,
    hass_ws_client: WebSocketGenerator,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a first install adds its own entities, the others stay as they are."""
    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {"type": "marketplace/repository/install", "repository": REPOSITORY_PLUGIN_ID}
    )
    assert (await client.receive_json())["success"]
    await hass.async_block_till_done()
    plugin_update = entity_registry.async_get_entity_id(
        Platform.UPDATE, DOMAIN, REPOSITORY_PLUGIN_ID
    )
    assert plugin_update
    state = hass.states.get(plugin_update)

    await client.send_json_auto_id(
        {
            "type": "marketplace/repository/install",
            "repository": REPOSITORY_INTEGRATION_ID,
        }
    )
    assert (await client.receive_json())["success"]
    await hass.async_block_till_done()

    # Removed and added again, the entity would have a new state object
    assert hass.states.get(plugin_update) is state
    assert entity_registry.async_get_entity_id(
        Platform.UPDATE, DOMAIN, REPOSITORY_INTEGRATION_ID
    )
    assert entity_registry.async_get_entity_id(
        Platform.SWITCH, DOMAIN, REPOSITORY_INTEGRATION_ID
    )


async def test_beta_release_notes_keep_the_stable_version(
    marketplace: MarketplaceManager,
) -> None:
    """Test reading release notes with pre-releases on does not make one stable."""
    repository = marketplace.repositories.get_by_id(REPOSITORY_INTEGRATION_ID)
    repository.data.installed = True
    repository.data.installed_version = "1.0.0"
    repository.data.last_version = "2.0.0"
    repository.data.prerelease = "3.0.0"
    repository.data.show_beta = True
    repository.data.published_tags = []
    entity = RepositoryUpdateEntity(marketplace, repository)

    assert await entity.async_release_notes()
    repository.data.show_beta = False

    # Reading the notes leaves the stable version alone, pre-release or not
    assert repository.data.last_version == "2.0.0"
    assert repository.display_available_version == "2.0.0"


async def test_integer_catalog_timestamp_can_be_stored(
    marketplace: MarketplaceManager,
) -> None:
    """Test a timestamp the catalog sends as a whole number is stored like any."""
    repository = marketplace.repositories.get_by_id(REPOSITORY_INTEGRATION_ID)
    data = await marketplace.data_client.async_get_category(
        RepositoryCategory.INTEGRATION
    )
    data[repository.data.id]["last_fetched"] = 2000000000
    VALIDATE_FETCHED_V2_REPO_DATA[RepositoryCategory.INTEGRATION](
        data[repository.data.id]
    )

    with patch.object(
        marketplace.data_client, "async_get_category", AsyncMock(return_value=data)
    ):
        await marketplace.async_get_category_repositories_from_catalog(
            RepositoryCategory.INTEGRATION
        )
    await marketplace.data.async_write()

    assert repository.data.last_fetched == dt_util.utc_from_timestamp(2000000000)


async def test_catalog_removal_is_noticed_while_running(
    hass: HomeAssistant, marketplace: MarketplaceManager, freezer: FrozenDateTimeFactory
) -> None:
    """Test a repository the catalog removes is noticed without a restart."""
    repository = marketplace.repositories.get_by_id(REPOSITORY_INTEGRATION_ID)
    await repository.async_install_repository()
    removed = [
        {
            "repository": repository.data.full_name,
            "removal_type": "removed",
            "reason": "Unmaintained",
        }
    ]

    with patch.object(
        marketplace.data_client, "async_get_removed", AsyncMock(return_value=removed)
    ):
        freezer.tick(timedelta(hours=6, seconds=1))
        async_fire_time_changed(hass, dt_util.utcnow())
        await hass.async_block_till_done()

    assert marketplace.repositories.is_removed(repository.data.full_name)


@pytest.mark.parametrize(
    ("removal", "translation_key", "placeholders"),
    [
        pytest.param(
            {"reason": "Unmaintained"},
            "removed",
            {"reason": "Unmaintained"},
            id="with_a_reason",
        ),
        pytest.param({}, "removed_without_reason", {}, id="without_a_reason"),
    ],
)
async def test_removed_repository_repair_reads_as_a_sentence(
    marketplace: MarketplaceManager,
    issue_registry: ir.IssueRegistry,
    removal: dict[str, str],
    translation_key: str,
    placeholders: dict[str, str],
) -> None:
    """Test the repair of a removed repository only names a reason it was given."""
    repository = marketplace.repositories.get_by_id(REPOSITORY_INTEGRATION_ID)
    await repository.async_install_repository()
    removed = [
        {"repository": repository.data.full_name, "removal_type": "removed"} | removal
    ]

    with patch.object(
        marketplace.data_client, "async_get_removed", AsyncMock(return_value=removed)
    ):
        await marketplace.async_handle_removed_repositories()

    issue = issue_registry.async_get_issue(
        DOMAIN, f"removed_{REPOSITORY_INTEGRATION_ID}"
    )
    assert issue is not None
    assert issue.config_entry_id == marketplace.configuration.config_entry.entry_id
    assert issue.translation_key == translation_key
    assert (
        issue.translation_placeholders
        == {
            "name": repository.data.full_name,
            "repository_id": REPOSITORY_INTEGRATION_ID,
        }
        | placeholders
    )


async def test_critical_removal_gets_no_removed_repair(
    marketplace: MarketplaceManager, issue_registry: ir.IssueRegistry
) -> None:
    """Test a critical removal leaves the repair to the critical check."""
    repository = marketplace.repositories.get_by_id(REPOSITORY_INTEGRATION_ID)
    await repository.async_install_repository()
    removed = [{"repository": repository.data.full_name, "removal_type": "critical"}]

    with patch.object(
        marketplace.data_client, "async_get_removed", AsyncMock(return_value=removed)
    ):
        await marketplace.async_handle_removed_repositories()

    assert repository.data.installed
    assert (
        issue_registry.async_get_issue(DOMAIN, f"removed_{REPOSITORY_INTEGRATION_ID}")
        is None
    )


async def test_unloaded_before_start_runs_no_startup_tasks(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test an entry unloaded before Home Assistant started leaves its tasks."""
    hass.set_state(CoreState.not_running)
    mock_config_entry.add_to_hass(hass)

    with patch.object(MarketplaceManager, "startup_tasks") as startup_tasks:
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()
        assert await hass.config_entries.async_unload(mock_config_entry.entry_id)

        hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
        await hass.async_block_till_done()

    startup_tasks.assert_not_called()


async def test_startup_tasks_wait_until_home_assistant_started(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test a slow catalog does not hold up Home Assistant starting."""
    hass.set_state(CoreState.not_running)
    mock_config_entry.add_to_hass(hass)

    with patch.object(MarketplaceManager, "startup_tasks") as startup_tasks:
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

        hass.bus.async_fire(EVENT_HOMEASSISTANT_START)
        await hass.async_block_till_done()
        startup_tasks.assert_not_called()

        hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
        await hass.async_block_till_done()

    startup_tasks.assert_called_once()


async def test_restart_repair_follows_a_new_repository_id(
    hass: HomeAssistant,
    marketplace: MarketplaceManager,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test the repair a reload reads the pending restart from moves along."""
    repository = marketplace.repositories.get_by_id(REPOSITORY_INTEGRATION_ID)
    repository.data.installed = True
    with patch(KNOWN_TO_THE_LOADER):
        await repository.async_install_repository()
    old_issue = f"restart_required_{REPOSITORY_INTEGRATION_ID}_{repository.ref}"
    assert issue_registry.async_get_issue(DOMAIN, old_issue)

    marketplace.async_set_repository_id(repository, "999999")

    assert issue_registry.async_get_issue(DOMAIN, old_issue) is None
    issue = issue_registry.async_get_issue(
        DOMAIN, f"restart_required_999999_{repository.ref}"
    )
    assert issue is not None
    assert issue.translation_key == "restart_required_update"


async def test_restart_repair_moves_during_update(
    marketplace: MarketplaceManager,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test an ID change during loader discovery leaves only the new repair."""
    repository = marketplace.repositories.get_by_id(REPOSITORY_INTEGRATION_ID)

    async def reload_components() -> set[str]:
        marketplace.async_set_repository_id(repository, "999999")
        return set()

    with patch(KNOWN_TO_THE_LOADER):
        await repository.async_install_repository(ref="1.0.0")
        previous_ref = repository.ref
        assert issue_registry.async_get_issue(
            DOMAIN, f"restart_required_{REPOSITORY_INTEGRATION_ID}_{previous_ref}"
        )
        with patch.object(repository, "reload_custom_components", reload_components):
            await repository.async_install_repository(ref="2.0.0")

    assert (
        issue_registry.async_get_issue(
            DOMAIN, f"restart_required_999999_{previous_ref}"
        )
        is None
    )
    assert issue_registry.async_get_issue(
        DOMAIN, f"restart_required_999999_{repository.ref}"
    )


@pytest.mark.parametrize(
    ("repository_class", "full_name", "file_name", "directory"),
    [
        pytest.param(
            PluginRepository, "owner/old-card", "old-card.js", "old-card", id="card"
        ),
        pytest.param(ThemeRepository, "owner/theme", "old.yaml", "old", id="theme"),
    ],
)
async def test_stored_install_keeps_the_folder_it_is_in(
    marketplace: MarketplaceManager,
    repository_class: type[Repository],
    full_name: str,
    file_name: str,
    directory: str,
) -> None:
    """Test an install stored before folders were kept is pinned to its folder."""
    repository = repository_class(marketplace, full_name)
    repository.data.id = "9100"
    marketplace.repositories.register(repository)

    marketplace.data.async_restore_repository(
        "9100", {"full_name": full_name, "installed": True, "file_name": file_name}
    )

    assert repository.data.directory == directory


async def test_unload_stops_a_recurring_run(
    hass: HomeAssistant, marketplace: MarketplaceManager, freezer: FrozenDateTimeFactory
) -> None:
    """Test a recurring run in flight does not carry on after an unload."""
    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def critical() -> list[dict[str, Any]]:
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.set()
            raise
        return []

    with patch.object(marketplace.data_client, "async_get_critical", critical):
        freezer.tick(timedelta(hours=6, seconds=1))
        async_fire_time_changed(hass, dt_util.utcnow())
        await started.wait()

        assert await hass.config_entries.async_unload(
            marketplace.configuration.config_entry.entry_id
        )

    assert cancelled.is_set()


@pytest.mark.parametrize(
    ("side_effect", "repair"),
    [
        pytest.param(None, True, id="loaded_in_this_run"),
        pytest.param(IntegrationNotLoaded("example"), False, id="never_loaded"),
    ],
)
async def test_uninstall_of_loaded_code_asks_for_a_restart(
    marketplace: MarketplaceManager,
    issue_registry: ir.IssueRegistry,
    side_effect: Exception | None,
    repair: bool,
) -> None:
    """Test code this run loaded keeps running, the user is told to restart."""
    repository = marketplace.repositories.get_by_id(REPOSITORY_INTEGRATION_ID)
    await repository.async_install_repository()
    assert repository.data.config_flow

    with patch(KNOWN_TO_THE_LOADER, side_effect=side_effect):
        await repository.uninstall()

    issue = issue_registry.async_get_issue(
        DOMAIN, f"restart_required_{REPOSITORY_INTEGRATION_ID}_uninstall"
    )
    assert (issue is not None) is repair
    assert repository.pending_restart is repair
