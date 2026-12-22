"""Tests for the Marketplace data handler."""

from pathlib import Path
import shutil
from typing import Any
from unittest.mock import patch

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.marketplace.base import MarketplaceManager, Repositories
from homeassistant.components.marketplace.const import DOMAIN, STORAGE_VERSION
from homeassistant.components.marketplace.enums import DisabledReason
from homeassistant.components.marketplace.repositories.base import Repository
from homeassistant.components.marketplace.utils.backup import Backup
from homeassistant.components.marketplace.utils.data import MarketplaceData
from homeassistant.components.marketplace.utils.storage import async_load_from_storage
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from . import create_install_folders, setup_integration
from .const import (
    COMMIT_ON_FEATURE,
    REPOSITORY_INTEGRATION,
    REPOSITORY_INTEGRATION_ID,
    REPOSITORY_PLUGIN_ID,
)

RESTORED_REPOSITORIES = {
    "1296269": {
        "category": "integration",
        "full_name": "hacs-test-org/integration-basic",
        "installed": True,
        "show_beta": True,
    },
    "1296267": {
        "category": "plugin",
        "full_name": "hacs-test-org/plugin-basic",
        "installed": False,
    },
}


async def _mocked_repositories(hass: HomeAssistant, key: str) -> Any:
    """Return the restored repositories, and nothing for the other keys."""
    return RESTORED_REPOSITORIES if key == "repositories" else {}


@pytest.mark.usefixtures("init_integration")
async def test_write_installed_repository(
    marketplace: MarketplaceManager,
    mock_repository: Repository,
    hass_storage: dict[str, Any],
) -> None:
    """Test an installed repository ends up in the stored data."""
    mock_repository.data.category = "integration"
    mock_repository.data.installed = True
    mock_repository.data.installed_version = "1"
    marketplace.repositories.register(mock_repository)

    await marketplace.data.async_write()

    stored = hass_storage[f"{DOMAIN}.repositories"]["data"]
    assert stored[str(mock_repository.data.id)]["installed"] is True
    assert stored[str(mock_repository.data.id)]["version_installed"] == "1"


async def test_stored_data_is_a_copy(
    marketplace: MarketplaceManager, mock_repository: Repository
) -> None:
    """Test the stored data shares nothing the event loop keeps changing.

    It is encoded in the executor, a list changing meanwhile would break that.
    """
    mock_repository.data.category = "integration"
    mock_repository.data.installed = True
    mock_repository.data.topics = ["lights"]
    mock_repository.data.authors = ["@frenck"]
    mock_repository.data.integration_categories = ["lighting"]
    mock_repository.data.connectivity = ["zigbee"]
    marketplace.repositories.register(mock_repository)

    marketplace.data.async_store_repository_data(mock_repository)
    stored = marketplace.data.content[str(mock_repository.data.id)]

    assert stored["topics"] == ["lights"]
    assert stored["topics"] is not mock_repository.data.topics
    assert stored["integration_categories"] == ["lighting"]
    assert (
        stored["integration_categories"]
        is not mock_repository.data.integration_categories
    )
    assert stored["connectivity"] == ["zigbee"]
    assert stored["connectivity"] is not mock_repository.data.connectivity
    assert stored["authors"] is not mock_repository.data.authors
    assert (
        stored["repository_manifest"]
        is not mock_repository.repository_manifest.manifest
    )


@pytest.mark.usefixtures("stored_repositories", "init_integration")
async def test_write_without_repositories(
    marketplace: MarketplaceManager,
    hass_storage: dict[str, Any],
) -> None:
    """Test writing with nothing registered empties the stored data."""
    assert hass_storage[f"{DOMAIN}.repositories"]["data"]

    marketplace.system.disabled_reason = None
    marketplace.repositories = Repositories()

    await marketplace.data.async_write()

    assert hass_storage[f"{DOMAIN}.repositories"]["data"] == {}


@pytest.mark.usefixtures("init_integration")
async def test_restore(
    marketplace: MarketplaceManager,
    config_dir: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test restoring registers the repositories and their attributes."""
    create_install_folders(config_dir, RESTORED_REPOSITORIES)
    data = MarketplaceData(marketplace)

    with patch(
        "homeassistant.components.marketplace.utils.data.async_load_from_storage",
        side_effect=_mocked_repositories,
    ):
        assert await data.restore()

    integration = marketplace.repositories.get_by_id("1296269")
    assert integration is marketplace.repositories.get_by_full_name(
        REPOSITORY_INTEGRATION
    )
    assert integration.data.show_beta is True
    assert integration.data.installed is True

    assert marketplace.repositories.get_by_id("1296267").data.installed is False

    assert marketplace.status.new is False
    assert "Loading base repository information" not in caplog.text


@pytest.mark.usefixtures("init_integration")
async def test_restore_names_the_repository_of_an_invalid_manifest_value(
    marketplace: MarketplaceManager,
    config_dir: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a stored hacs.json value that is left out names its repository.

    Every repository in the catalog is stored, so the warning can be for one
    that is not installed.
    """
    create_install_folders(config_dir, RESTORED_REPOSITORIES)
    data = MarketplaceData(marketplace)
    stored = {
        entry: dict(repo_data) for entry, repo_data in RESTORED_REPOSITORIES.items()
    }
    assert stored["1296267"].get("installed", False) is False
    stored["1296267"]["manifest"] = {"zip_release": "yes"}

    async def mocked_load(hass: HomeAssistant, storage_key: str) -> Any:
        """Return the stored repositories."""
        return stored if storage_key == "repositories" else {}

    with patch(
        "homeassistant.components.marketplace.utils.data.async_load_from_storage",
        side_effect=mocked_load,
    ):
        assert await data.restore()

    full_name = stored["1296267"]["full_name"]
    assert (
        f"Ignoring zip_release in hacs.json of {full_name}, 'yes' is not valid"
        in caplog.text
    )


@pytest.mark.parametrize(
    ("stored_categories", "expected"),
    [
        pytest.param(["energy.ev_charging"], ["energy.ev_charging"], id="categories"),
        pytest.param("energy", [], id="broken"),
    ],
)
@pytest.mark.usefixtures("init_integration")
async def test_restore_integration_categories(
    marketplace: MarketplaceManager,
    config_dir: Path,
    stored_categories: Any,
    expected: list[str],
) -> None:
    """Test the categories of an integration survive a restart."""
    create_install_folders(config_dir, RESTORED_REPOSITORIES)
    data = MarketplaceData(marketplace)
    stored = {
        entry: dict(repo_data) for entry, repo_data in RESTORED_REPOSITORIES.items()
    }
    stored["1296269"]["integration_categories"] = stored_categories

    async def mocked_load(hass: HomeAssistant, storage_key: str) -> Any:
        """Return the stored repositories."""
        return stored if storage_key == "repositories" else {}

    with patch(
        "homeassistant.components.marketplace.utils.data.async_load_from_storage",
        side_effect=mocked_load,
    ):
        assert await data.restore()

    assert (
        marketplace.repositories.get_by_id("1296269").data.integration_categories
        == expected
    )


@pytest.mark.parametrize(
    ("stored_connectivity", "expected"),
    [
        pytest.param(["zigbee", "cloud"], ["zigbee", "cloud"], id="connectivity"),
        pytest.param("zigbee", [], id="broken"),
    ],
)
@pytest.mark.usefixtures("init_integration")
async def test_restore_connectivity(
    marketplace: MarketplaceManager,
    config_dir: Path,
    stored_connectivity: Any,
    expected: list[str],
) -> None:
    """Test the connectivity of an integration survives a restart."""
    create_install_folders(config_dir, RESTORED_REPOSITORIES)
    data = MarketplaceData(marketplace)
    stored = {
        entry: dict(repo_data) for entry, repo_data in RESTORED_REPOSITORIES.items()
    }
    stored["1296269"]["connectivity"] = stored_connectivity

    async def mocked_load(hass: HomeAssistant, storage_key: str) -> Any:
        """Return the stored repositories."""
        return stored if storage_key == "repositories" else {}

    with patch(
        "homeassistant.components.marketplace.utils.data.async_load_from_storage",
        side_effect=mocked_load,
    ):
        assert await data.restore()

    assert marketplace.repositories.get_by_id("1296269").data.connectivity == expected


@pytest.mark.usefixtures("init_integration")
async def test_restore_skips_placeholder_repository(
    marketplace: MarketplaceManager,
) -> None:
    """Test the placeholder repository id is not restored."""
    data = MarketplaceData(marketplace)

    async def mocked_load(hass: HomeAssistant, key: str) -> Any:
        """Return a stored repository carrying the placeholder id."""
        if key != "repositories":
            return {}
        return {"0": {"category": "integration", "full_name": "test/test"}}

    with patch(
        "homeassistant.components.marketplace.utils.data.async_load_from_storage",
        side_effect=mocked_load,
    ):
        assert await data.restore()

    assert marketplace.repositories.get_by_id("0") is None


@pytest.mark.parametrize(
    "broken",
    [
        pytest.param(None, id="null"),
        pytest.param("an entry", id="string"),
        pytest.param({"category": "theme"}, id="no_full_name"),
    ],
)
@pytest.mark.usefixtures("init_integration")
async def test_restore_skips_a_broken_entry(
    marketplace: MarketplaceManager,
    config_dir: Path,
    caplog: pytest.LogCaptureFixture,
    broken: Any,
) -> None:
    """Test one stored repository that can not be restored leaves the rest alone."""
    create_install_folders(config_dir, RESTORED_REPOSITORIES)
    data = MarketplaceData(marketplace)

    async def mocked_load(hass: HomeAssistant, key: str) -> Any:
        """Return the stored repositories with a broken one among them."""
        if key != "repositories":
            return {}
        return RESTORED_REPOSITORIES | {"9999": broken}

    with patch(
        "homeassistant.components.marketplace.utils.data.async_load_from_storage",
        side_effect=mocked_load,
    ):
        assert await data.restore()

    assert marketplace.repositories.get_by_id("1296269").data.installed is True
    assert marketplace.repositories.get_by_id("9999") is None
    assert "Skipping stored repository 9999" in caplog.text


@pytest.mark.usefixtures("init_integration")
async def test_restore_names_the_legacy_file_it_could_not_read(
    marketplace: MarketplaceManager, caplog: pytest.LogCaptureFixture
) -> None:
    """Test the file to restore is the one that could not be read, not ours."""
    data = MarketplaceData(marketplace)

    with patch(
        "homeassistant.components.marketplace.utils.data.async_load_from_storage",
        side_effect=HomeAssistantError(
            "Error while loading /config/.storage/hacs.hacs: unexpected character"
        ),
    ):
        assert not await data.restore()

    assert "/config/.storage/hacs.hacs" in caplog.text
    assert ".storage/marketplace.common" not in caplog.text


@pytest.mark.parametrize(
    ("key", "value"),
    [
        pytest.param("last_fetched", 1e20, id="timestamp_out_of_range"),
        pytest.param("last_fetched", "yesterday", id="timestamp_not_a_number"),
        pytest.param("manifest", ["a list"], id="manifest_not_an_object"),
    ],
)
@pytest.mark.usefixtures("init_integration")
async def test_restore_an_entry_with_an_unreadable_field(
    marketplace: MarketplaceManager, config_dir: Path, key: str, value: Any
) -> None:
    """Test a field that can not be read does not cost the install its record."""
    create_install_folders(config_dir, RESTORED_REPOSITORIES)
    data = MarketplaceData(marketplace)
    stored = {
        entry: dict(repo_data) for entry, repo_data in RESTORED_REPOSITORIES.items()
    }
    stored["1296269"][key] = value

    async def mocked_load(hass: HomeAssistant, storage_key: str) -> Any:
        """Return the stored repositories, one with a field that is broken."""
        return stored if storage_key == "repositories" else {}

    with patch(
        "homeassistant.components.marketplace.utils.data.async_load_from_storage",
        side_effect=mocked_load,
    ):
        assert await data.restore()

    assert marketplace.repositories.get_by_id("1296269").data.installed is True


@pytest.mark.usefixtures("init_integration")
async def test_restore_keeps_what_checking_a_selection_needs(
    marketplace: MarketplaceManager, config_dir: Path
) -> None:
    """Test the default branch a stored commit is checked with survives a restart."""
    create_install_folders(config_dir, RESTORED_REPOSITORIES)
    data = MarketplaceData(marketplace)
    kept = {"default_branch": "main", "selected_tag": COMMIT_ON_FEATURE}
    stored = {
        entry: dict(repo_data) for entry, repo_data in RESTORED_REPOSITORIES.items()
    }
    stored["1296269"].update(kept)

    async def mocked_load(hass: HomeAssistant, storage_key: str) -> Any:
        """Return the stored repositories."""
        return stored if storage_key == "repositories" else {}

    with patch(
        "homeassistant.components.marketplace.utils.data.async_load_from_storage",
        side_effect=mocked_load,
    ):
        assert await data.restore()

    repository = marketplace.repositories.get_by_id("1296269")
    data.async_store_repository_data(repository)
    assert {key: data.content["1296269"][key] for key in kept} == kept


@pytest.mark.usefixtures("init_integration")
async def test_unrestorable_entry_is_kept_in_storage(
    hass: HomeAssistant, marketplace: MarketplaceManager, config_dir: Path
) -> None:
    """Test an entry that can not be restored is written back as it was."""
    create_install_folders(config_dir, RESTORED_REPOSITORIES)
    data = MarketplaceData(marketplace)
    restore = data.async_restore_repository

    def restore_or_fail(entry: str, repository_data: dict[str, Any]) -> None:
        if entry == "1296269":
            raise ValueError("Something in it can not be read")
        restore(entry, repository_data)

    with (
        patch(
            "homeassistant.components.marketplace.utils.data.async_load_from_storage",
            side_effect=_mocked_repositories,
        ),
        patch.object(data, "async_restore_repository", restore_or_fail),
    ):
        assert await data.restore()
    await data.async_write()

    stored = await async_load_from_storage(hass, "repositories")
    assert stored["1296269"] == RESTORED_REPOSITORIES["1296269"]


@pytest.mark.parametrize(
    "side_effect",
    [
        pytest.param([["a list"]], id="list"),
        pytest.param(["a string"], id="string"),
        pytest.param(NotImplementedError, id="unknown_storage_version"),
    ],
)
@pytest.mark.usefixtures("init_integration")
async def test_restore_unusable_file(
    marketplace: MarketplaceManager,
    caplog: pytest.LogCaptureFixture,
    side_effect: Any,
) -> None:
    """Test a file that is not what the Marketplace wrote fails the restore."""
    data = MarketplaceData(marketplace)

    with patch(
        "homeassistant.components.marketplace.utils.data.async_load_from_storage",
        side_effect=side_effect,
    ):
        assert not await data.restore()

    assert ".storage/marketplace.common" in caplog.text


@pytest.mark.parametrize("unreadable", ["common", "repositories"])
@pytest.mark.usefixtures("init_integration")
async def test_restore_unreadable_data(
    marketplace: MarketplaceManager,
    caplog: pytest.LogCaptureFixture,
    unreadable: str,
) -> None:
    """Test an unreadable file fails the restore, it is not taken as empty."""
    data = MarketplaceData(marketplace)
    load = async_load_from_storage

    async def load_from_storage(hass: HomeAssistant, key: str) -> Any:
        if key == unreadable:
            raise HomeAssistantError("Not valid JSON")
        return await load(hass, key)

    with patch(
        "homeassistant.components.marketplace.utils.data.async_load_from_storage",
        load_from_storage,
    ):
        assert not await data.restore()

    assert "Not valid JSON" in caplog.text


@pytest.mark.parametrize("corrupt", ["common", "repositories"])
@pytest.mark.usefixtures("init_integration")
async def test_restore_file_moved_aside_as_corrupt(
    marketplace: MarketplaceManager,
    config_dir: Path,
    caplog: pytest.LogCaptureFixture,
    corrupt: str,
) -> None:
    """Test a storage file renamed as corrupt fails the restore.

    The helper loads nothing for a renamed file, which would otherwise look
    like a first setup, and the first save would make the loss permanent.
    """
    storage = config_dir / ".storage"
    storage.mkdir(exist_ok=True)
    corrupt_copy = storage / f"{DOMAIN}.{corrupt}.corrupt.2026-11-02T10:00:00+00:00"
    corrupt_copy.write_text("{")
    data = MarketplaceData(marketplace)

    with patch(
        "homeassistant.components.marketplace.utils.data.async_load_from_storage",
        return_value={},
    ):
        assert not await data.restore()

    assert str(corrupt_copy) in caplog.text
    assert marketplace.status.new is False


@pytest.mark.usefixtures("init_integration")
async def test_restore_ignores_a_stale_corrupt_copy(
    marketplace: MarketplaceManager,
    config_dir: Path,
) -> None:
    """Test a corrupt copy only counts while the original file is missing."""
    storage = config_dir / ".storage"
    storage.mkdir(exist_ok=True)
    for key in ("common", "repositories"):
        (storage / f"{DOMAIN}.{key}").write_text("{}")
        (storage / f"{DOMAIN}.{key}.corrupt.2026-11-02T10:00:00+00:00").write_text("{")
    data = MarketplaceData(marketplace)

    with patch(
        "homeassistant.components.marketplace.utils.data.async_load_from_storage",
        return_value={},
    ):
        assert await data.restore()

    assert marketplace.status.new is True


@pytest.mark.usefixtures("init_integration")
async def test_restore_without_stored_data_is_a_first_setup(
    marketplace: MarketplaceManager,
    config_dir: Path,
) -> None:
    """Test no stored data and no corrupt copy is a first setup."""
    (config_dir / ".storage").mkdir(exist_ok=True)
    data = MarketplaceData(marketplace)

    with patch(
        "homeassistant.components.marketplace.utils.data.async_load_from_storage",
        return_value={},
    ):
        assert await data.restore()

    assert marketplace.status.new is True


@pytest.mark.usefixtures("init_integration")
async def test_restore_default_repositories(
    marketplace: MarketplaceManager,
    config_dir: Path,
) -> None:
    """Test the repositories the catalog listed stay default without the catalog."""
    stored = {
        "1296269": {**RESTORED_REPOSITORIES["1296269"], "default": True},
        "1296267": RESTORED_REPOSITORIES["1296267"],
    }
    create_install_folders(config_dir, stored)
    marketplace.repositories._default_repositories.clear()
    data = MarketplaceData(marketplace)

    with patch(
        "homeassistant.components.marketplace.utils.data.async_load_from_storage",
        side_effect=lambda hass, key: stored if key == "repositories" else {},
    ):
        assert await data.restore()

    assert marketplace.repositories.is_default("1296269")
    assert not marketplace.repositories.is_default("1296267")


@pytest.mark.usefixtures("init_integration")
async def test_write_default_repositories(
    marketplace: MarketplaceManager,
    hass_storage: dict[str, Any],
) -> None:
    """Test only the repositories the catalog lists are written as default."""
    marketplace.repositories._default_repositories.discard(REPOSITORY_PLUGIN_ID)
    assert marketplace.repositories.is_default(REPOSITORY_INTEGRATION_ID)

    await marketplace.data.async_write()

    stored = hass_storage[f"{DOMAIN}.repositories"]["data"]
    assert stored[REPOSITORY_INTEGRATION_ID]["default"] is True
    assert "default" not in stored[REPOSITORY_PLUGIN_ID]


@pytest.mark.parametrize(
    ("last_version", "last_commit"),
    [
        pytest.param("1.0.0", None, id="release"),
        pytest.param(None, "abc1234", id="commit"),
    ],
)
@pytest.mark.usefixtures("init_integration")
async def test_uninstalled_default_keeps_the_catalog_version(
    marketplace: MarketplaceManager,
    mock_repository_integration: Repository,
    hass_storage: dict[str, Any],
    last_version: str | None,
    last_commit: str | None,
) -> None:
    """Test a start without the catalog still installs the version it named.

    Without it the install goes through the GitHub API and its rate limit.
    """
    repository = mock_repository_integration
    repository.data.last_version = last_version
    repository.data.last_commit = last_commit
    marketplace.repositories.register(repository, default=True)

    await marketplace.data.async_write()
    stored = hass_storage[f"{DOMAIN}.repositories"]["data"]
    repository.data.last_version = repository.data.last_commit = None
    marketplace.repositories._default_repositories.clear()
    data = MarketplaceData(marketplace)

    with patch(
        "homeassistant.components.marketplace.utils.data.async_load_from_storage",
        side_effect=lambda hass, key: stored if key == "repositories" else {},
    ):
        assert await data.restore()

    assert repository._catalog_version(None) == (last_version or last_commit)


@pytest.mark.parametrize(
    ("reason", "written"),
    [
        pytest.param(DisabledReason.RATE_LIMIT, True, id="rate_limit"),
        pytest.param(DisabledReason.INVALID_TOKEN, True, id="invalid_token"),
        pytest.param(DisabledReason.REMOVED, False, id="removed"),
    ],
)
@pytest.mark.usefixtures("stored_repositories", "init_integration")
async def test_write_while_disabled(
    marketplace: MarketplaceManager,
    hass_storage: dict[str, Any],
    reason: DisabledReason,
    written: bool,
) -> None:
    """Test an install while GitHub is out of reach is still saved."""
    repository = marketplace.repositories.get_by_id(REPOSITORY_INTEGRATION_ID)
    repository.data.installed_version = "2.0.0"
    marketplace.disable(reason)

    await marketplace.data.async_write()

    stored = hass_storage[f"{DOMAIN}.repositories"]["data"][REPOSITORY_INTEGRATION_ID]
    assert (stored.get("version_installed") == "2.0.0") is written


@pytest.mark.usefixtures("stored_repositories")
async def test_write_on_unload(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test unloading writes the restored data back out."""
    await setup_integration(hass, mock_config_entry)

    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    stored = hass_storage[f"{DOMAIN}.repositories"]["data"]
    assert stored[REPOSITORY_INTEGRATION_ID]["full_name"] == REPOSITORY_INTEGRATION
    assert stored[REPOSITORY_INTEGRATION_ID]["installed"] is True


@pytest.mark.usefixtures("stored_repositories")
async def test_installs_deleted_by_hand_are_forgotten(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    config_dir: Path,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test what was deleted from disk no longer counts as installed."""
    shutil.rmtree(config_dir / "www" / "community" / "plugin-basic")

    await setup_integration(hass, mock_config_entry)
    marketplace = mock_config_entry.runtime_data

    plugin = marketplace.repositories.get_by_id(REPOSITORY_PLUGIN_ID)
    assert plugin.data.installed is False
    assert plugin.data.installed_version is None
    assert not entity_registry.async_get_entity_id(
        Platform.UPDATE, DOMAIN, REPOSITORY_PLUGIN_ID
    )

    # What is still on disk stays installed
    integration = marketplace.repositories.get_by_id(REPOSITORY_INTEGRATION_ID)
    assert integration.data.installed is True


@pytest.mark.usefixtures("stored_repositories")
async def test_install_waiting_on_its_backup_stays_installed(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, config_dir: Path
) -> None:
    """Test an install whose backup could not be put back yet is not forgotten."""
    folder = config_dir / "www" / "community" / "plugin-basic"
    backup = config_dir / ".storage" / "marketplace_backups" / "interrupted"
    (backup / "content").mkdir(parents=True)
    (backup / "target").write_text("www/community/plugin-basic")
    # An update moved it into the backup, then Home Assistant stopped
    folder.rmdir()

    with patch.object(Backup, "restore", side_effect=OSError("Read-only")):
        await setup_integration(hass, mock_config_entry)

    plugin = mock_config_entry.runtime_data.repositories.get_by_id(REPOSITORY_PLUGIN_ID)
    assert plugin.data.installed is True
    assert (backup / "content").exists()


@pytest.mark.usefixtures("stored_repositories")
async def test_broken_symlink_stays_installed(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, config_dir: Path
) -> None:
    """Test a folder that is a symlink to something not there right now stays."""
    folder = config_dir / "www" / "community" / "plugin-basic"
    folder.rmdir()
    folder.symlink_to(config_dir / "not-mounted")

    await setup_integration(hass, mock_config_entry)

    plugin = mock_config_entry.runtime_data.repositories.get_by_id(REPOSITORY_PLUGIN_ID)
    assert plugin.data.installed is True


@pytest.mark.parametrize(
    ("files_on_disk", "installed"),
    [
        pytest.param(["other.jinja", "example.jinja"], True, id="present"),
        pytest.param(["other.jinja"], False, id="deleted"),
    ],
)
async def test_template_deleted_by_hand(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    mock_config_entry: MockConfigEntry,
    config_dir: Path,
    files_on_disk: list[str],
    installed: bool,
) -> None:
    """Test a template counts by its own file, not the folder it shares."""
    hass_storage[f"{DOMAIN}.repositories"] = {
        "version": STORAGE_VERSION,
        "data": {
            "1296268": {
                "category": "template",
                "full_name": "hacs-test-org/template-basic",
                "installed": True,
                "file_name": "example.jinja",
                "version_installed": "1.0.0",
            }
        },
    }
    templates = config_dir / "custom_templates"
    templates.mkdir()
    for name in files_on_disk:
        (templates / name).touch()

    await setup_integration(hass, mock_config_entry)

    template = mock_config_entry.runtime_data.repositories.get_by_id("1296268")
    assert template.data.installed is installed
