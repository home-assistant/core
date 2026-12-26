"""Test reconnecting Marketplace repositories to existing integration files."""

import asyncio
import json
from pathlib import Path
import sys
from types import ModuleType
from typing import Any
from unittest.mock import Mock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry, async_load_json_object_fixture
from pytest_homeassistant.components.repairs import (
    process_repair_fix_flow,
    start_repair_fix_flow,
)
from pytest_homeassistant.typing import ClientSessionGenerator, WebSocketGenerator

from homeassistant.components.marketplace import base
from homeassistant.components.marketplace.const import (
    DOMAIN,
    LEGACY_HACS_STORAGE_VERSION,
    SIGNAL_REPOSITORY_INSTALLED,
    STORAGE_VERSION,
)
from homeassistant.components.marketplace.data_client import CatalogClient
from homeassistant.components.marketplace.enums import (
    MarketplaceStage,
    RepositoryCategory,
)
from homeassistant.components.marketplace.exceptions import (
    MarketplaceError,
    NotModifiedError,
)
from homeassistant.components.marketplace.migration import LEGACY_HACS_DOMAIN
from homeassistant.components.update import (
    DOMAIN as UPDATE_DOMAIN,
    UpdateEntityStateAttribute,
    UpdateService,
    UpdateServiceArgument,
)
from homeassistant.const import (
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    CommonServiceArgument,
    Platform,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er, issue_registry as ir
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.loader import Integration, async_get_custom_components
from homeassistant.setup import async_setup_component

from . import get_marketplace, mocked_response, setup_integration
from .conftest import MarketplaceResponses
from .const import REPOSITORY_INTEGRATION, REPOSITORY_INTEGRATION_ID

VERSION = "0.9.0"
ISSUE_ID = f"recover_install_{REPOSITORY_INTEGRATION_ID}"


@pytest.fixture
def disconnected_manifest(
    config_dir: Path,
    hass_storage: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    request: pytest.FixtureRequest,
) -> Path:
    """Leave the integration files in place with an incomplete repository record."""
    records = {
        REPOSITORY_INTEGRATION_ID: {
            "category": "integration",
            "domain": "example",
            "full_name": REPOSITORY_INTEGRATION,
        },
    }
    source = getattr(request, "param", DOMAIN)
    if source == LEGACY_HACS_DOMAIN:
        storage = config_dir / ".storage"
        storage.mkdir(exist_ok=True)
        (storage / "hacs.repositories").write_text(
            json.dumps({"version": LEGACY_HACS_STORAGE_VERSION, "data": records})
        )
    elif source == DOMAIN:
        hass_storage[f"{DOMAIN}.repositories"] = {
            "version": STORAGE_VERSION,
            "data": records,
        }
    folder = config_dir / "custom_components" / "example"
    folder.mkdir(parents=True)
    root = ModuleType("custom_components")
    root.__path__ = [str(folder.parent)]
    monkeypatch.setitem(sys.modules, "custom_components", root)
    (folder / "__init__.py").touch()
    manifest = folder / "manifest.json"
    manifest.write_text(
        json.dumps(
            {
                "domain": "example",
                "name": "Basic integration",
                "version": VERSION,
                "issue_tracker": f"https://github.com/{REPOSITORY_INTEGRATION}/issues",
            }
        )
    )
    return manifest


@pytest.fixture
def old_update_entity(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    request: pytest.FixtureRequest,
) -> er.RegistryEntry:
    """Leave an update entity with its original registry ID and name."""
    mock_config_entry.add_to_hass(hass)
    entry = entity_registry.async_get_or_create(
        Platform.UPDATE,
        getattr(request, "param", DOMAIN),
        REPOSITORY_INTEGRATION_ID,
        config_entry=mock_config_entry,
        suggested_object_id="original_custom_integration",
    )
    entry.write_unavailable_state(hass)
    return entry


async def _confirm_recovery(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    old_update_entity: er.RegistryEntry,
) -> None:
    """Confirm the offer through Repairs."""
    client = await hass_client()
    flow = await start_repair_fix_flow(client, DOMAIN, ISSUE_ID)
    assert flow["step_id"] == "confirm"
    assert flow["description_placeholders"] == {
        "repository": REPOSITORY_INTEGRATION,
        "domain": "example",
        "version": VERSION,
    }
    assert hass.states.is_state(old_update_entity.entity_id, STATE_UNAVAILABLE)
    result = await process_repair_fix_flow(client, flow["flow_id"])
    assert result["type"] == "create_entry"
    await hass.async_block_till_done()


async def _install_update(
    hass: HomeAssistant, entry: er.RegistryEntry, version: str | None = None
) -> None:
    """Request an update through the original entity."""
    target = {CommonServiceArgument.ENTITY_ID: entry.entity_id}
    await hass.services.async_call(
        UPDATE_DOMAIN,
        UpdateService.INSTALL,
        {UpdateServiceArgument.VERSION: version} if version else {},
        target=target,
        blocking=True,
    )


@pytest.mark.usefixtures("enable_custom_integrations", "disconnected_manifest")
@pytest.mark.parametrize(
    ("disconnected_manifest", "old_update_entity"),
    [
        pytest.param(LEGACY_HACS_DOMAIN, LEGACY_HACS_DOMAIN, id="hacs-takeover"),
        pytest.param(DOMAIN, DOMAIN, id="already-migrated"),
    ],
    indirect=True,
)
async def test_confirm_install(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
    old_update_entity: er.RegistryEntry,
    hass_storage: dict[str, Any],
) -> None:
    """Only take ownership after confirmation, even with exact upstream links."""
    assert await async_setup_component(hass, "repairs", {})
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    await _confirm_recovery(hass, hass_client, old_update_entity)
    assert issue_registry.async_get_issue(DOMAIN, ISSUE_ID) is None

    state = hass.states.get(old_update_entity.entity_id)
    assert state is not None
    assert state.state == STATE_ON
    assert state.attributes[UpdateEntityStateAttribute.INSTALLED_VERSION] == VERSION
    assert state.attributes[UpdateEntityStateAttribute.LATEST_VERSION] == "1.0.0"
    saved = hass_storage[f"{DOMAIN}.repositories"]["data"][REPOSITORY_INTEGRATION_ID]
    assert saved["installed"] is True
    assert "version_installed" not in saved
    assert saved["recovered_version"] == VERSION


@pytest.mark.usefixtures("enable_custom_integrations", "disconnected_manifest")
async def test_unmanaged_install_stays_unmanaged(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """An on-disk package alone cannot establish Marketplace ownership."""
    await setup_integration(hass, mock_config_entry)
    assert issue_registry.async_get_issue(DOMAIN, ISSUE_ID) is None

    assert (
        entity_registry.async_get_entity_id(
            Platform.UPDATE, DOMAIN, REPOSITORY_INTEGRATION_ID
        )
        is None
    )


@pytest.mark.usefixtures("enable_custom_integrations")
@pytest.mark.parametrize(
    ("issue_tracker", "documentation"),
    [
        pytest.param("https://github.com/test/fork/issues", None, id="fork"),
        pytest.param("https://github.com/org", None, id="missing-repository"),
        pytest.param("https://[invalid", None, id="invalid-url"),
        pytest.param(
            f"http://github.com/{REPOSITORY_INTEGRATION}", None, id="http-only"
        ),
        pytest.param(
            f"https://github.com/{REPOSITORY_INTEGRATION}/issues",
            "http://github.com/other/fork",
            id="conflicting-http",
        ),
        pytest.param(
            f"https://github.com/{REPOSITORY_INTEGRATION}/../../other/fork",
            None,
            id="dot-segments",
        ),
        pytest.param(
            f"https://github.com/{REPOSITORY_INTEGRATION}/issues",
            f"https://github.com/{REPOSITORY_INTEGRATION}/%2e%2e/other",
            id="encoded-traversal",
        ),
        pytest.param(
            f"https://github.com/other/fork/issues/github.com/{REPOSITORY_INTEGRATION}/issues",
            None,
            id="nested-repository",
        ),
        pytest.param(
            f"https://example.com/github.com/{REPOSITORY_INTEGRATION}/issues",
            None,
            id="unrelated-host",
        ),
    ],
)
async def test_does_not_claim_another_source(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
    old_update_entity: er.RegistryEntry,
    disconnected_manifest: Path,
    issue_tracker: str,
    documentation: str | None,
) -> None:
    """Keep an orphaned entity unavailable when the manifest points elsewhere."""
    manifest = json.loads(disconnected_manifest.read_text())
    manifest["issue_tracker"] = issue_tracker
    if documentation:
        manifest["documentation"] = documentation
    disconnected_manifest.write_text(json.dumps(manifest))
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get(old_update_entity.entity_id)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE
    assert issue_registry.async_get_issue(DOMAIN, ISSUE_ID) is None


@pytest.mark.usefixtures("enable_custom_integrations")
@pytest.mark.parametrize(
    "change",
    [
        pytest.param(
            {"issue_tracker": "https://github.com/other/fork/issues"}, id="fork"
        ),
        pytest.param({"domain": "other"}, id="domain"),
        pytest.param({"version": "0.9.1"}, id="different-version"),
        pytest.param({"name": "  "}, id="empty-name"),
        pytest.param(None, id="malformed-json"),
    ],
)
async def test_replaced_manifest(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
    old_update_entity: er.RegistryEntry,
    disconnected_manifest: Path,
    change: dict[str, str] | None,
) -> None:
    """A cached integration cannot establish ownership after a replacement."""
    assert "example" in await async_get_custom_components(hass)
    manifest = json.loads(disconnected_manifest.read_text())
    disconnected_manifest.write_text(
        "{" if change is None else json.dumps(manifest | change)
    )
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get(old_update_entity.entity_id)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE
    assert issue_registry.async_get_issue(DOMAIN, ISSUE_ID) is None


@pytest.mark.usefixtures("enable_custom_integrations")
async def test_missing_manifest_name(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
    old_update_entity: er.RegistryEntry,
    disconnected_manifest: Path,
    hass_storage: dict[str, Any],
) -> None:
    """A package without a name must not interrupt Marketplace startup."""
    manifest = json.loads(disconnected_manifest.read_text())
    del manifest["name"]
    disconnected_manifest.write_text(json.dumps(manifest))
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get(old_update_entity.entity_id)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE
    assert issue_registry.async_get_issue(DOMAIN, ISSUE_ID) is None
    # Unloading awaits the startup task and saves the repository records.
    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    saved = hass_storage[f"{DOMAIN}.repositories"]["data"][REPOSITORY_INTEGRATION_ID]
    assert not saved.get("installed")


@pytest.mark.usefixtures("enable_custom_integrations")
@pytest.mark.parametrize("github_token", [None])
@pytest.mark.parametrize("disconnected_manifest", [None], indirect=True)
async def test_uninstall_recovered_catalog_repository(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_config_entry: MockConfigEntry,
    old_update_entity: er.RegistryEntry,
    disconnected_manifest: Path,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Uninstall the recovered package without a stored record or GitHub account."""
    assert await async_setup_component(hass, "repairs", {})
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    await _confirm_recovery(hass, hass_client, old_update_entity)

    state = hass.states.get(old_update_entity.entity_id)
    assert state is not None
    assert state.attributes[UpdateEntityStateAttribute.INSTALLED_VERSION] == VERSION

    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {
            "type": "marketplace/repository/uninstall",
            "repository": REPOSITORY_INTEGRATION_ID,
        }
    )
    assert (await client.receive_json())["success"]
    assert not disconnected_manifest.parent.exists()


@pytest.mark.usefixtures("enable_custom_integrations", "disconnected_manifest")
@pytest.mark.parametrize("change", ["unregister", "domain", "installing"])
async def test_registration_changes_during_recovery(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
    old_update_entity: er.RegistryEntry,
    change: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A refresh during the scan must not transfer ownership to a stale candidate."""

    async def scan(hass: HomeAssistant) -> dict[str, Integration]:
        integrations = await async_get_custom_components(hass)
        repositories = get_marketplace(hass).repositories
        repo = repositories.get_by_id(REPOSITORY_INTEGRATION_ID)
        assert repo is not None
        if change == "unregister":
            repositories.unregister(repo)
        elif change == "installing":
            monkeypatch.setattr(type(repo), "installing", property(lambda _: True))
        else:
            repo.data.domain = "other"
        return integrations

    installed = Mock()
    unsubscribe = async_dispatcher_connect(hass, SIGNAL_REPOSITORY_INSTALLED, installed)
    with patch(
        "homeassistant.components.marketplace.utils.data.async_get_custom_components",
        scan,
    ):
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    unsubscribe()
    installed.assert_not_called()
    state = hass.states.get(old_update_entity.entity_id)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE
    assert issue_registry.async_get_issue(DOMAIN, ISSUE_ID) is None
    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)


@pytest.mark.usefixtures("enable_custom_integrations", "disconnected_manifest")
@pytest.mark.parametrize("excluded", ["archived", "critical"])
async def test_saved_exclusions(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
    old_update_entity: er.RegistryEntry,
    hass_storage: dict[str, Any],
    excluded: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Retained exclusions still apply when the critical feed is offline."""
    record = hass_storage[f"{DOMAIN}.repositories"]["data"][REPOSITORY_INTEGRATION_ID]
    record.update(default=True, last_version="1.0.0")
    hass_storage[f"{DOMAIN}.active_critical"] = {
        "version": STORAGE_VERSION,
        "data": {
            "repositories": [REPOSITORY_INTEGRATION] if excluded == "critical" else []
        },
    }
    if excluded == "archived":
        hass_storage[f"{DOMAIN}.common"] = {
            "version": STORAGE_VERSION,
            "data": {
                "archived_repositories": [None, 42, REPOSITORY_INTEGRATION.upper()]
            },
        }
    else:
        hass_storage[f"{DOMAIN}.critical"] = {
            "version": STORAGE_VERSION,
            "data": [{"repository": REPOSITORY_INTEGRATION, "acknowledged": True}],
        }
    with patch.object(
        CatalogClient, "async_get_critical", side_effect=MarketplaceError("offline")
    ):
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    state = hass.states.get(old_update_entity.entity_id)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE
    assert issue_registry.async_get_issue(DOMAIN, ISSUE_ID) is None
    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    if excluded == "archived":
        assert "invalid archived repository" in caplog.text


@pytest.mark.usefixtures("enable_custom_integrations", "disconnected_manifest")
async def test_empty_critical_feed(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
    old_update_entity: er.RegistryEntry,
    hass_storage: dict[str, Any],
) -> None:
    """A successful empty feed supersedes the saved critical list."""
    hass_storage[f"{DOMAIN}.critical"] = {
        "version": STORAGE_VERSION,
        "data": [{"repository": REPOSITORY_INTEGRATION, "acknowledged": True}],
    }
    with patch.object(CatalogClient, "async_get_critical", return_value=[]):
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    assert issue_registry.async_get_issue(DOMAIN, ISSUE_ID)
    assert hass.states.is_state(old_update_entity.entity_id, STATE_UNAVAILABLE)


@pytest.mark.usefixtures("enable_custom_integrations", "disconnected_manifest")
@pytest.mark.parametrize("feed", ["critical", "removed"])
async def test_live_removal(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
    old_update_entity: er.RegistryEntry,
    feed: str,
) -> None:
    """Live removals apply regardless of the catalog's capitalization."""
    removal = {
        "repository": REPOSITORY_INTEGRATION.upper(),
        "reason": "Removed",
        "link": None,
    }
    with patch.object(CatalogClient, f"async_get_{feed}", return_value=[removal]):
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    assert hass.states.is_state(old_update_entity.entity_id, STATE_UNAVAILABLE)
    assert issue_registry.async_get_issue(DOMAIN, ISSUE_ID) is None


@pytest.mark.usefixtures("enable_custom_integrations", "disconnected_manifest")
async def test_unrestorable_owner(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
    old_update_entity: er.RegistryEntry,
    hass_storage: dict[str, Any],
) -> None:
    """A retained install still owns its domain when its metadata cannot load."""
    owner = {
        "category": "integration",
        "domain": "example",
        "full_name": "other/owner",
        "installed": True,
        "topics": None,
    }
    hass_storage[f"{DOMAIN}.repositories"]["data"]["12345"] = owner
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert hass.states.is_state(old_update_entity.entity_id, STATE_UNAVAILABLE)
    assert issue_registry.async_get_issue(DOMAIN, ISSUE_ID) is None
    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    assert hass_storage[f"{DOMAIN}.repositories"]["data"]["12345"] == owner


@pytest.mark.usefixtures("enable_custom_integrations", "disconnected_manifest")
async def test_recreated_repository(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
    old_update_entity: er.RegistryEntry,
    hass_storage: dict[str, Any],
    entity_registry: er.EntityRegistry,
) -> None:
    """A repository recreated with the same name cannot inherit an orphan."""
    records = hass_storage[f"{DOMAIN}.repositories"]["data"]
    records["12345"] = records.pop(REPOSITORY_INTEGRATION_ID)
    entity_registry.async_update_entity(
        old_update_entity.entity_id, new_unique_id="12345"
    )
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert (
        entity_registry.async_get_entity_id(Platform.UPDATE, DOMAIN, "12345")
        == old_update_entity.entity_id
    )
    assert hass.states.is_state(old_update_entity.entity_id, STATE_UNAVAILABLE)
    assert issue_registry.async_get_issue(DOMAIN, ISSUE_ID) is None
    assert issue_registry.async_get_issue(DOMAIN, "recover_install_12345") is None


@pytest.mark.usefixtures("enable_custom_integrations")
@pytest.mark.parametrize("change", ["files", "repository", "removal"])
async def test_stale_confirmation(
    change: str,
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
    old_update_entity: er.RegistryEntry,
    disconnected_manifest: Path,
) -> None:
    """Recheck the package and its repository when the user submits the form."""
    assert await async_setup_component(hass, "repairs", {})
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    client = await hass_client()
    flow = await start_repair_fix_flow(client, DOMAIN, ISSUE_ID)
    if change == "files":
        disconnected_manifest.write_text("{}")
    elif change == "repository":
        repo = get_marketplace(hass).repositories.get_by_id(REPOSITORY_INTEGRATION_ID)
        assert repo
        repo.data.full_name = "other/replacement"
        manifest = json.loads(disconnected_manifest.read_text())
        manifest["issue_tracker"] = "https://github.com/other/replacement/issues"
        disconnected_manifest.write_text(json.dumps(manifest))
    else:
        get_marketplace(hass).repositories.removed_repository(
            REPOSITORY_INTEGRATION.upper()
        )
    result = await process_repair_fix_flow(client, flow["flow_id"])
    assert result["type"] == "abort"
    assert result["reason"] == "no_longer_available"
    assert hass.states.is_state(old_update_entity.entity_id, STATE_UNAVAILABLE)
    assert issue_registry.async_get_issue(DOMAIN, ISSUE_ID) is None


@pytest.mark.usefixtures("enable_custom_integrations", "disconnected_manifest")
async def test_ignore_recovery(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
    old_update_entity: er.RegistryEntry,
    hass_storage: dict[str, Any],
) -> None:
    """Ignoring a repair keeps a local build unmanaged across reloads."""
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    ir.async_ignore_issue(hass, DOMAIN, ISSUE_ID, ignore=True)
    with patch.object(
        CatalogClient, "async_get_removed", side_effect=MarketplaceError("offline")
    ):
        assert await hass.config_entries.async_reload(mock_config_entry.entry_id)
        await hass.async_block_till_done()
    await get_marketplace(hass).async_handle_removed_repositories()

    issue = issue_registry.async_get_issue(DOMAIN, ISSUE_ID)
    assert issue and issue.dismissed_version
    assert hass.states.is_state(old_update_entity.entity_id, STATE_UNAVAILABLE)
    saved = hass_storage[f"{DOMAIN}.repositories"]["data"][REPOSITORY_INTEGRATION_ID]
    assert not saved.get("installed")


@pytest.mark.usefixtures(
    "enable_custom_integrations", "disconnected_manifest", "old_update_entity"
)
@pytest.mark.parametrize("error", [MarketplaceError("offline"), NotModifiedError()])
@pytest.mark.parametrize("feed", ["removed", "critical"])
async def test_wait_for_removals(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
    error: MarketplaceError,
    feed: str,
) -> None:
    """An initial error or 304 cannot establish that a repository is safe."""
    with patch.object(CatalogClient, f"async_get_{feed}", side_effect=error):
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()
    assert issue_registry.async_get_issue(DOMAIN, ISSUE_ID) is None
    marketplace = get_marketplace(hass)
    refresh = (
        marketplace.async_handle_removed_repositories
        if feed == "removed"
        else marketplace.async_handle_critical_repositories
    )
    with patch.object(
        CatalogClient, f"async_get_{feed}", side_effect=[[], NotModifiedError()]
    ):
        await refresh()
        await refresh()
    assert feed not in marketplace.unreachable_feeds
    assert issue_registry.async_get_issue(DOMAIN, ISSUE_ID)


@pytest.mark.usefixtures(
    "enable_custom_integrations", "disconnected_manifest", "old_update_entity"
)
@pytest.mark.parametrize("disconnected_manifest", [None], indirect=True)
async def test_catalog_recovers(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Offer recovery once the catalog can identify a missing repository."""
    with patch.object(
        CatalogClient, "async_get_category", side_effect=MarketplaceError("offline")
    ):
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()
    assert issue_registry.async_get_issue(DOMAIN, ISSUE_ID) is None
    await get_marketplace(hass).async_get_all_category_repositories()
    assert issue_registry.async_get_issue(DOMAIN, ISSUE_ID)


@pytest.mark.usefixtures("enable_custom_integrations", "disconnected_manifest")
@pytest.mark.parametrize(
    ("release", "ref"),
    [
        pytest.param({"last_version": "release_1.0.0"}, "release_1.0.0", id="release"),
        pytest.param(
            {"last_version": "Battery_sim_0.9.0"}, "Battery_sim_0.9.0", id="same"
        ),
        pytest.param(
            {"last_version": "Battery_sim_0.8.0"}, "Battery_sim_0.8.0", id="older"
        ),
        pytest.param({"last_version": "latest"}, "latest", id="floating-tag"),
        pytest.param({}, "1234567", id="numeric-commit"),
        pytest.param({}, "abcdef1", id="commit"),
    ],
)
async def test_recovered_version_is_not_a_ref(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_config_entry: MockConfigEntry,
    old_update_entity: er.RegistryEntry,
    response_mocker: MarketplaceResponses,
    release: dict[str, str],
    ref: str,
) -> None:
    """Show the manifest version but use catalog refs for remote requests."""
    feed = await async_load_json_object_fixture(
        hass, "proxy/data-v2.hacs.xyz/integration/data.json", DOMAIN
    )
    entry = feed[REPOSITORY_INTEGRATION_ID]
    entry["last_commit"] = "abcdef1" if release else ref
    entry.pop("last_version")
    entry.update(release)
    url = "https://data-v2.hacs.xyz/integration/data.json"
    response_mocker.add(url, mocked_response(url, json_content=feed), keep=True)
    assert await async_setup_component(hass, "repairs", {})
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    await _confirm_recovery(hass, hass_client, old_update_entity)
    assert await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    marketplace = get_marketplace(hass)
    repo = marketplace.repositories.get_by_id(REPOSITORY_INTEGRATION_ID)
    assert repo
    assert repo.data.installed_version is None
    assert repo.data.installed_commit is None
    assert repo.data.releases is bool(release)
    state = hass.states.get(old_update_entity.entity_id)
    assert state
    assert state.attributes[UpdateEntityStateAttribute.INSTALLED_VERSION] == VERSION
    assert state.attributes[UpdateEntityStateAttribute.LATEST_VERSION] == ref
    assert state.state == STATE_OFF
    assert not repo.pending_update
    with patch.object(repo, "async_install_repository") as install:
        with pytest.raises(HomeAssistantError) as error:
            await _install_update(hass, old_update_entity)
        assert error.value.translation_key == "no_update_available"
        install.assert_not_awaited()
        await _install_update(hass, old_update_entity, ref)
        install.assert_awaited_once_with(ref=ref)
    with patch.object(
        marketplace, "async_download_file", return_value=b"README"
    ) as download:
        await repo.get_documentation(filename="README.md")
    assert (
        download.call_args.args[0].path == f"{REPOSITORY_INTEGRATION}/{ref}/README.md"
    )


@pytest.mark.usefixtures(
    "enable_custom_integrations", "disconnected_manifest", "old_update_entity"
)
async def test_critical_delisting(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
    hass_storage: dict[str, Any],
) -> None:
    """An empty live list supersedes removal history even on an offline restart."""
    critical = {"repository": REPOSITORY_INTEGRATION, "reason": "Removed", "link": None}
    with patch.object(CatalogClient, "async_get_critical", return_value=[critical]):
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()
    assert issue_registry.async_get_issue(DOMAIN, ISSUE_ID) is None
    marketplace = get_marketplace(hass)
    with patch.object(CatalogClient, "async_get_critical", return_value=[]):
        await marketplace.async_handle_critical_repositories()
    assert issue_registry.async_get_issue(DOMAIN, ISSUE_ID)
    assert hass_storage[f"{DOMAIN}.critical"]["data"]
    with patch.object(
        CatalogClient, "async_get_critical", side_effect=MarketplaceError("offline")
    ):
        await marketplace.async_handle_critical_repositories()
        assert await hass.config_entries.async_reload(mock_config_entry.entry_id)
        await hass.async_block_till_done()
    assert issue_registry.async_get_issue(DOMAIN, ISSUE_ID)


@pytest.mark.usefixtures(
    "enable_custom_integrations", "disconnected_manifest", "old_update_entity"
)
async def test_critical_refresh_during_confirmation(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    hass_client: ClientSessionGenerator,
) -> None:
    """A critical listing takes effect before removal processing yields."""
    assert await async_setup_component(hass, "repairs", {})
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    marketplace = get_marketplace(hass)
    client = await hass_client()
    flow = await start_repair_fix_flow(client, DOMAIN, ISSUE_ID)
    critical = {
        "repository": REPOSITORY_INTEGRATION.upper(),
        "reason": "Removed",
        "link": None,
    }
    loading = asyncio.Event()
    resume = asyncio.Event()
    load = base.async_load_from_storage

    async def pause_load(hass: HomeAssistant, key: str) -> Any:
        loading.set()
        await resume.wait()
        return await load(hass, key)

    with (
        patch.object(CatalogClient, "async_get_critical", return_value=[critical]),
        patch.object(base, "async_load_from_storage", pause_load),
    ):
        task = asyncio.create_task(marketplace.async_handle_critical_repositories())
        try:
            await loading.wait()
            result = await process_repair_fix_flow(client, flow["flow_id"])
        finally:
            resume.set()
            await task
    assert result["type"] == "abort"
    assert not marketplace.repositories.list_installed


@pytest.mark.usefixtures(
    "enable_custom_integrations", "disconnected_manifest", "old_update_entity"
)
async def test_reload_during_confirmation(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    hass_client: ClientSessionGenerator,
    hass_storage: dict[str, Any],
) -> None:
    """A reload cannot replace the manager between scanning and saving."""
    assert await async_setup_component(hass, "repairs", {})
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    client = await hass_client()
    flow = await start_repair_fix_flow(client, DOMAIN, ISSUE_ID)
    reading = asyncio.Event()
    resume = asyncio.Event()

    async def pause_scan(hass: HomeAssistant) -> dict[str, Integration]:
        reading.set()
        await resume.wait()
        return await async_get_custom_components(hass)

    with patch(
        "homeassistant.components.marketplace.utils.data.async_get_custom_components",
        pause_scan,
    ):
        confirming = asyncio.create_task(
            process_repair_fix_flow(client, flow["flow_id"])
        )
        await reading.wait()
        reload_task = asyncio.create_task(
            hass.config_entries.async_reload(mock_config_entry.entry_id)
        )
        await asyncio.sleep(0)
        resume.set()
        assert (await confirming)["type"] == "create_entry"
        assert await reload_task
    await hass.async_block_till_done()
    assert hass_storage[f"{DOMAIN}.repositories"]["data"][REPOSITORY_INTEGRATION_ID][
        "installed"
    ]
    assert get_marketplace(hass).repositories.list_installed


@pytest.mark.usefixtures(
    "enable_custom_integrations", "disconnected_manifest", "old_update_entity"
)
async def test_reinstall_clears_repair(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Installing normally makes the recovery suggestion obsolete."""
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert issue_registry.async_get_issue(DOMAIN, ISSUE_ID)
    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {
            "type": "marketplace/repository/install",
            "repository": REPOSITORY_INTEGRATION_ID,
        }
    )
    assert (await client.receive_json())["success"]
    assert issue_registry.async_get_issue(DOMAIN, ISSUE_ID) is None


@pytest.mark.usefixtures(
    "enable_custom_integrations", "disconnected_manifest", "old_update_entity"
)
@pytest.mark.parametrize("names", [None, [REPOSITORY_INTEGRATION.upper()]])
async def test_saved_active_critical(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    hass_storage: dict[str, Any],
    issue_registry: ir.IssueRegistry,
    names: list[str] | None,
) -> None:
    """A 304 without a live list cannot clear a saved or unreadable exclusion."""
    hass_storage[f"{DOMAIN}.active_critical"] = {
        "version": STORAGE_VERSION,
        "data": {"repositories": names},
    }
    with patch.object(
        CatalogClient, "async_get_critical", side_effect=NotModifiedError
    ):
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()
    assert issue_registry.async_get_issue(DOMAIN, ISSUE_ID) is None
    with patch.object(CatalogClient, "async_get_critical", return_value=[]):
        await get_marketplace(hass).async_handle_critical_repositories()
    assert issue_registry.async_get_issue(DOMAIN, ISSUE_ID)


@pytest.mark.usefixtures(
    "enable_custom_integrations", "disconnected_manifest", "old_update_entity"
)
async def test_both_feeds_must_clear(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """A critical delisting cannot lift an independent ordinary removal."""
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    marketplace = get_marketplace(hass)
    removal = {"repository": REPOSITORY_INTEGRATION, "reason": "removed", "link": None}
    with (
        patch.object(CatalogClient, "async_get_removed", side_effect=[[removal], []]),
        patch.object(CatalogClient, "async_get_critical", side_effect=[[removal], []]),
    ):
        await marketplace.async_handle_removed_repositories()
        await marketplace.async_handle_critical_repositories()
        await marketplace.async_handle_critical_repositories()
        await marketplace.async_get_all_category_repositories()
        assert issue_registry.async_get_issue(DOMAIN, ISSUE_ID) is None
        await marketplace.async_handle_removed_repositories()
        with patch.object(
            CatalogClient, "async_get_category", side_effect=NotModifiedError
        ):
            await marketplace.async_get_all_category_repositories()
    assert issue_registry.async_get_issue(DOMAIN, ISSUE_ID)


@pytest.mark.usefixtures("enable_custom_integrations")
async def test_critical_relisting(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_config_entry: MockConfigEntry,
    old_update_entity: er.RegistryEntry,
    disconnected_manifest: Path,
    hass_storage: dict[str, Any],
) -> None:
    """A previous acknowledgement and a failed cache write cannot prevent removal."""
    assert await async_setup_component(hass, "repairs", {})
    removal = {"repository": REPOSITORY_INTEGRATION, "reason": "Removed", "link": None}
    save = base.async_save_to_storage

    async def fail_snapshot(hass: HomeAssistant, key: str, data: Any) -> None:
        if key == "active_critical":
            raise NotImplementedError
        await save(hass, key, data)

    with patch.object(
        CatalogClient, "async_get_critical", side_effect=[[removal], [], [removal]]
    ):
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()
        marketplace = get_marketplace(hass)
        assert hass_storage[f"{DOMAIN}.critical"]["data"][0]["acknowledged"]
        await marketplace.async_handle_critical_repositories()
        await _confirm_recovery(hass, hass_client, old_update_entity)
        with (
            patch.object(base, "async_save_to_storage", fail_snapshot),
            patch.object(hass, "async_stop") as stop,
        ):
            await marketplace.async_handle_critical_repositories()
            await hass.async_block_till_done()
            stop.assert_awaited_once_with(100)
    assert not disconnected_manifest.parent.exists()
    assert not hass_storage[f"{DOMAIN}.critical"]["data"][0]["acknowledged"]


@pytest.mark.usefixtures(
    "enable_custom_integrations", "disconnected_manifest", "old_update_entity"
)
async def test_confirmation_during_startup(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """A repair opened before reload cannot confer ownership on a replacement ID."""
    assert await async_setup_component(hass, "repairs", {})
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    client = await hass_client()
    flow = await start_repair_fix_flow(client, DOMAIN, ISSUE_ID)
    feed = await async_load_json_object_fixture(
        hass, "proxy/data-v2.hacs.xyz/integration/data.json", DOMAIN
    )
    waiting = asyncio.Event()
    resume = asyncio.Event()
    get_category = CatalogClient.async_get_category

    async def paused_catalog(
        client: CatalogClient, category: str
    ) -> dict[str, dict[str, Any]]:
        if category == RepositoryCategory.INTEGRATION:
            waiting.set()
            await resume.wait()
            return {"12345": feed[REPOSITORY_INTEGRATION_ID]}
        return await get_category(client, category)

    with patch.object(CatalogClient, "async_get_category", paused_catalog):
        try:
            assert await hass.config_entries.async_reload(mock_config_entry.entry_id)
            await waiting.wait()
            marketplace = get_marketplace(hass)
            assert marketplace.stage == MarketplaceStage.STARTUP
            result = await process_repair_fix_flow(client, flow["flow_id"])
            assert result["type"] == "abort"
            assert result["reason"] == "retry_later"
            assert issue_registry.async_get_issue(DOMAIN, ISSUE_ID)
        finally:
            resume.set()
            await hass.async_block_till_done()
    replacement = marketplace.repositories.get_by_id("12345")
    assert replacement and not replacement.data.installed
    assert issue_registry.async_get_issue(DOMAIN, ISSUE_ID) is None


@pytest.mark.usefixtures("enable_custom_integrations", "disconnected_manifest")
@pytest.mark.parametrize("confirm", [False, True])
async def test_failed_reinstall_during_scan(
    confirm: bool,
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_config_entry: MockConfigEntry,
    old_update_entity: er.RegistryEntry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """A normal install that starts during the scan and fails leaves a usable repair."""
    assert await async_setup_component(hass, "repairs", {})
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    marketplace = get_marketplace(hass)
    repo = marketplace.repositories.get_by_id(REPOSITORY_INTEGRATION_ID)
    assert repo
    if confirm:
        client = await hass_client()
        flow = await start_repair_fix_flow(client, DOMAIN, ISSUE_ID)
    installing: asyncio.Task[None]

    async def begin_install(hass: HomeAssistant) -> dict[str, Integration]:
        nonlocal installing
        installing = hass.async_create_task(repo.async_install_repository())
        await asyncio.sleep(0)
        assert repo.installing
        return await async_get_custom_components(hass)

    with (
        patch(
            "homeassistant.components.marketplace.utils.data.async_get_custom_components",
            begin_install,
        ),
        patch.object(
            repo,
            "_async_install_repository",
            side_effect=MarketplaceError("download failed"),
        ),
    ):
        if confirm:
            result = await process_repair_fix_flow(client, flow["flow_id"])
            assert result["type"] == "abort"
            assert result["reason"] == "retry_later"
        else:
            await marketplace.data.async_offer_install_recovery()
        with pytest.raises(MarketplaceError, match="download failed"):
            await installing
    assert not repo.data.installed
    assert issue_registry.async_get_issue(DOMAIN, ISSUE_ID)
    await _confirm_recovery(hass, hass_client, old_update_entity)


@pytest.mark.usefixtures("enable_custom_integrations")
async def test_update_recovered_install(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    hass_ws_client: WebSocketGenerator,
    mock_config_entry: MockConfigEntry,
    old_update_entity: er.RegistryEntry,
    disconnected_manifest: Path,
    issue_registry: ir.IssueRegistry,
    hass_storage: dict[str, Any],
) -> None:
    """A normal update replaces the recovered version through reload and uninstall."""
    assert await async_setup_component(hass, "repairs", {})
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    await _confirm_recovery(hass, hass_client, old_update_entity)
    await _install_update(hass, old_update_entity)
    saved = hass_storage[f"{DOMAIN}.repositories"]["data"][REPOSITORY_INTEGRATION_ID]
    assert saved["version_installed"] == "1.0.0"
    assert "recovered_version" not in saved
    assert await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    state = hass.states.get(old_update_entity.entity_id)
    assert state and state.state == STATE_OFF
    assert state.attributes[UpdateEntityStateAttribute.INSTALLED_VERSION] == "1.0.0"
    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {
            "type": "marketplace/repository/uninstall",
            "repository": REPOSITORY_INTEGRATION_ID,
        }
    )
    assert (await client.receive_json())["success"]
    assert not disconnected_manifest.parent.exists()
    assert await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert issue_registry.async_get_issue(DOMAIN, ISSUE_ID) is None
    repo = get_marketplace(hass).repositories.get_by_id(REPOSITORY_INTEGRATION_ID)
    assert repo and not repo.data.installed and repo.recovered_version is None


@pytest.mark.usefixtures(
    "enable_custom_integrations", "disconnected_manifest", "old_update_entity"
)
@pytest.mark.parametrize("replacement", [False, True])
async def test_catalog_changes_before_confirmation(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
    replacement: bool,
) -> None:
    """An outage defers confirmation, while a new catalog can revoke the offer."""
    assert await async_setup_component(hass, "repairs", {})
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    client = await hass_client()
    flow = await start_repair_fix_flow(client, DOMAIN, ISSUE_ID)
    marketplace = get_marketplace(hass)
    refresh = marketplace.async_get_category_repositories_from_catalog
    feed = await async_load_json_object_fixture(
        hass, "proxy/data-v2.hacs.xyz/integration/data.json", DOMAIN
    )
    other = {
        **feed[REPOSITORY_INTEGRATION_ID],
        "full_name": "other/other",
        "domain": "other",
    }
    with patch.object(
        CatalogClient,
        "async_get_category",
        side_effect=[MarketplaceError("offline"), NotModifiedError(), {"12345": other}],
    ):
        await refresh(RepositoryCategory.INTEGRATION)
        if replacement:
            await refresh(RepositoryCategory.INTEGRATION)
            await refresh(RepositoryCategory.INTEGRATION)
        result = await process_repair_fix_flow(client, flow["flow_id"])
        assert result["type"] == "abort"
        if replacement:
            assert result["reason"] == "no_longer_available"
            assert issue_registry.async_get_issue(DOMAIN, ISSUE_ID) is None
        else:
            assert result["reason"] == "retry_later"
            await refresh(RepositoryCategory.INTEGRATION)
            assert issue_registry.async_get_issue(DOMAIN, ISSUE_ID)


@pytest.mark.usefixtures("enable_custom_integrations", "disconnected_manifest")
async def test_recovery_write_failure(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_config_entry: MockConfigEntry,
    old_update_entity: er.RegistryEntry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """A failed save must not publish a managed install or consume the repair."""
    assert await async_setup_component(hass, "repairs", {})
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    marketplace = get_marketplace(hass)
    client = await hass_client()
    flow = await start_repair_fix_flow(client, DOMAIN, ISSUE_ID)
    with patch.object(
        marketplace.data,
        "async_write",
        side_effect=HomeAssistantError("store unavailable"),
    ):
        result = await process_repair_fix_flow(client, flow["flow_id"])
    assert result["type"] == "abort"
    assert result["reason"] == "retry_later"
    await hass.async_block_till_done()
    assert not marketplace.repositories.list_installed
    assert issue_registry.async_get_issue(DOMAIN, ISSUE_ID)
    assert hass.states.is_state(old_update_entity.entity_id, STATE_UNAVAILABLE)
    await _confirm_recovery(hass, hass_client, old_update_entity)
