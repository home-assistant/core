"""Test reconnecting Marketplace repositories to existing integration files."""

import json
from pathlib import Path
import sys
from types import ModuleType
from typing import Any
from unittest.mock import Mock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.typing import WebSocketGenerator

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
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.loader import Integration, async_get_custom_components

from . import get_marketplace, setup_integration
from .const import REPOSITORY_INTEGRATION, REPOSITORY_INTEGRATION_ID

VERSION = "0.9.0"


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


@pytest.mark.usefixtures("enable_custom_integrations", "disconnected_manifest")
@pytest.mark.parametrize(
    ("disconnected_manifest", "old_update_entity"),
    [
        pytest.param(LEGACY_HACS_DOMAIN, LEGACY_HACS_DOMAIN, id="hacs-takeover"),
        pytest.param(DOMAIN, DOMAIN, id="already-migrated"),
    ],
    indirect=True,
)
async def test_recovers_install_on_startup(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    old_update_entity: er.RegistryEntry,
    hass_storage: dict[str, Any],
) -> None:
    """Restore updates for the installed version through the original entity."""
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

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
    entity_registry: er.EntityRegistry,
) -> None:
    """An on-disk package alone cannot establish Marketplace ownership."""
    await setup_integration(hass, mock_config_entry)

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


@pytest.mark.usefixtures("enable_custom_integrations")
async def test_missing_manifest_name(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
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
    # Unloading awaits the startup task and saves the repository records.
    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    saved = hass_storage[f"{DOMAIN}.repositories"]["data"][REPOSITORY_INTEGRATION_ID]
    assert not saved.get("installed")


@pytest.mark.usefixtures("enable_custom_integrations")
@pytest.mark.parametrize("github_token", [None])
@pytest.mark.parametrize("disconnected_manifest", [None], indirect=True)
async def test_uninstall_recovered_catalog_repository(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    old_update_entity: er.RegistryEntry,
    disconnected_manifest: Path,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Uninstall the recovered package without a stored record or GitHub account."""
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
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
@pytest.mark.parametrize("change", ["unregister", "domain"])
async def test_registration_changes_during_recovery(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    old_update_entity: er.RegistryEntry,
    change: str,
) -> None:
    """A refresh during the scan must not transfer ownership to a stale candidate."""

    async def scan(hass: HomeAssistant) -> dict[str, Integration]:
        integrations = await async_get_custom_components(hass)
        repositories = get_marketplace(hass).repositories
        repo = repositories.get_by_id(REPOSITORY_INTEGRATION_ID)
        assert repo is not None
        if change == "unregister":
            repositories.unregister(repo)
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
    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)


@pytest.mark.usefixtures("enable_custom_integrations", "disconnected_manifest")
@pytest.mark.parametrize("excluded", ["archived", "critical"])
async def test_saved_exclusions(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    old_update_entity: er.RegistryEntry,
    hass_storage: dict[str, Any],
    excluded: str,
) -> None:
    """Retained exclusions still apply when the critical feed is offline."""
    record = hass_storage[f"{DOMAIN}.repositories"]["data"][REPOSITORY_INTEGRATION_ID]
    record.update(default=True, last_version="1.0.0")
    if excluded == "archived":
        hass_storage[f"{DOMAIN}.common"] = {
            "version": STORAGE_VERSION,
            "data": {"archived_repositories": [REPOSITORY_INTEGRATION]},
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
    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
