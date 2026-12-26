"""Test reconnecting Marketplace repositories to existing integration files."""

import json
from pathlib import Path
import sys
from types import ModuleType
from typing import Any
from unittest.mock import Mock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.repairs import (
    process_repair_fix_flow,
    start_repair_fix_flow,
)
from pytest_homeassistant.typing import ClientSessionGenerator, WebSocketGenerator

from homeassistant.components.marketplace.const import (
    DOMAIN,
    LEGACY_HACS_STORAGE_VERSION,
    SIGNAL_REPOSITORY_INSTALLED,
    STORAGE_VERSION,
)
from homeassistant.components.marketplace.data_client import CatalogClient
from homeassistant.components.marketplace.exceptions import MarketplaceError
from homeassistant.components.marketplace.migration import LEGACY_HACS_DOMAIN
from homeassistant.components.update import UpdateEntityStateAttribute
from homeassistant.const import STATE_ON, STATE_UNAVAILABLE, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er, issue_registry as ir
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.loader import Integration, async_get_custom_components
from homeassistant.setup import async_setup_component

from . import get_marketplace, setup_integration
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
    assert saved["version_installed"] == VERSION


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
    assert await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    issue = issue_registry.async_get_issue(DOMAIN, ISSUE_ID)
    assert issue and issue.dismissed_version
    assert hass.states.is_state(old_update_entity.entity_id, STATE_UNAVAILABLE)
    saved = hass_storage[f"{DOMAIN}.repositories"]["data"][REPOSITORY_INTEGRATION_ID]
    assert not saved.get("installed")
