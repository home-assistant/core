"""Tests for the Marketplace update entities."""

import asyncio
from http import HTTPStatus
import json
import logging
from pathlib import Path
import re
from typing import Any
from unittest.mock import patch

from aiohttp import ClientError
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, MockUser
from pytest_homeassistant.test_util.aiohttp import (
    AiohttpClientMocker,
    AiohttpClientMockResponse,
)
from pytest_homeassistant.typing import WebSocketGenerator
from syrupy.assertion import SnapshotAssertion
from yarl import URL

from homeassistant.auth.models import User
from homeassistant.components.homeassistant import (
    DOMAIN as HOME_ASSISTANT_DOMAIN,
    HomeAssistantService,
)
from homeassistant.components.marketplace.base import MarketplaceManager
from homeassistant.components.marketplace.const import CONF_WARNING_ACCEPTED, DOMAIN
from homeassistant.components.marketplace.enums import (
    DisabledReason,
    MarketplaceSignal,
    RepositoryCategory,
)
from homeassistant.components.marketplace.exceptions import (
    MarketplaceError,
    NotModifiedError,
)
from homeassistant.components.marketplace.repositories.base import Repository
from homeassistant.components.marketplace.update import (
    GITHUB_RATE_LIMIT_WINDOW,
    RepositoryUpdateEntity,
)
from homeassistant.components.update import (
    DOMAIN as UPDATE_DOMAIN,
    UpdateService,
    UpdateServiceArgument,
)
from homeassistant.config_entries import SOURCE_SYSTEM
from homeassistant.const import Platform, TargetKey
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

from . import (
    CategoryTestData,
    assert_api_usage,
    category_test_data_parametrized,
    get_marketplace,
    github_api_calls,
    mocked_response,
)
from .conftest import MarketplaceResponses
from .const import (
    REPOSITORY_INTEGRATION,
    REPOSITORY_INTEGRATION_ID,
    REPOSITORY_PLUGIN,
    REPOSITORY_PLUGIN_ID,
    TOKEN,
)


@pytest.fixture
async def installed_repository(
    hass: HomeAssistant,
    marketplace: MarketplaceManager,
    category_test_data: CategoryTestData,
) -> Repository:
    """Return an installed repository with its entities loaded."""
    repository = marketplace.repositories.get_by_full_name(
        category_test_data["repository"]
    )
    repository.data.installed = True
    repository.data.installed_version = category_test_data["version_base"]
    # An installed repository has its files on disk
    Path(repository.localpath).mkdir(parents=True, exist_ok=True)

    await hass.config_entries.async_reload(
        marketplace.configuration.config_entry.entry_id
    )
    await hass.async_block_till_done()

    return get_marketplace(hass).repositories.get_by_full_name(
        category_test_data["repository"]
    )


@pytest.fixture
async def integration_update_entity(
    hass: HomeAssistant,
    marketplace: MarketplaceManager,
    entity_registry: er.EntityRegistry,
) -> str:
    """Return the update entity of an installed integration repository."""
    repository = marketplace.repositories.get_by_id(REPOSITORY_INTEGRATION_ID)
    repository.data.installed = True
    repository.data.installed_version = "1.0.0"
    # An installed repository has its files on disk
    Path(repository.localpath).mkdir(parents=True, exist_ok=True)

    await hass.config_entries.async_reload(
        marketplace.configuration.config_entry.entry_id
    )
    await hass.async_block_till_done()

    return entity_registry.async_get_entity_id(
        Platform.UPDATE, DOMAIN, REPOSITORY_INTEGRATION_ID
    )


@pytest.mark.parametrize("category_test_data", category_test_data_parametrized())
async def test_update_entity(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    installed_repository: Repository,
    category_test_data: CategoryTestData,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the update entity of every repository category."""
    entity_id = entity_registry.async_get_entity_id(
        Platform.UPDATE, DOMAIN, category_test_data["id"]
    )
    assert entity_id is not None

    assert entity_registry.async_get(entity_id) == snapshot(name="entry")
    assert hass.states.get(entity_id) == snapshot(name="state")


def _info_about(caplog: pytest.LogCaptureFixture, subject: str) -> list[str]:
    """Return the info level messages that mention the subject."""
    return [
        record.getMessage()
        for record in caplog.records
        if record.levelno == logging.INFO and subject in record.getMessage()
    ]


@pytest.mark.parametrize(
    "answer",
    [
        pytest.param(NotModifiedError(), id="not_modified"),
        pytest.param({}, id="new_catalog"),
    ],
)
async def test_update_entity_follows_its_catalog(
    hass: HomeAssistant,
    integration_update_entity: str,
    caplog: pytest.LogCaptureFixture,
    answer: Exception | dict[str, Any],
) -> None:
    """Test a catalog that can not be reached makes its update entities unavailable."""
    marketplace = get_marketplace(hass)

    with patch.object(marketplace.repositories, "is_default", return_value=True):
        with patch.object(
            marketplace.data_client,
            "async_get_category",
            side_effect=MarketplaceError("no route to host"),
        ):
            # Once to go away, once more that is not news anymore
            for _ in range(2):
                await marketplace.async_get_category_repositories_from_catalog(
                    RepositoryCategory.INTEGRATION
                )
        await hass.async_block_till_done()
        assert hass.states.get(integration_update_entity).state == "unavailable"

        with patch.object(
            marketplace.data_client, "async_get_category", side_effect=[answer]
        ):
            await marketplace.async_get_category_repositories_from_catalog(
                RepositoryCategory.INTEGRATION
            )
        await hass.async_block_till_done()
        assert hass.states.get(integration_update_entity).state == "off"

    assert _info_about(caplog, "catalog of integration") == [
        "The catalog of integration can not be reached: no route to host",
        "The catalog of integration can be reached again",
    ]


async def test_update_entity_follows_its_repository_on_github(
    hass: HomeAssistant,
    integration_update_entity: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a repository added from a link follows GitHub, not the catalog."""
    marketplace = get_marketplace(hass)
    repository = marketplace.repositories.get_by_id(REPOSITORY_INTEGRATION_ID)
    coordinator = marketplace.coordinators[repository.data.category]

    with patch.object(marketplace.repositories, "is_default", return_value=False):
        with patch.object(
            repository,
            "async_get_repository_object",
            side_effect=MarketplaceError("no route to host"),
        ):
            for _ in range(2):
                await repository._async_update_repository_object(
                    ignore_issues=True, force=False
                )
        coordinator.async_update_listeners()
        await hass.async_block_till_done()
        assert hass.states.get(integration_update_entity).state == "unavailable"

        with patch.object(
            repository, "async_get_repository_object", side_effect=NotModifiedError
        ):
            await repository._async_update_repository_object(
                ignore_issues=True, force=False
            )
        coordinator.async_update_listeners()
        await hass.async_block_till_done()
        assert hass.states.get(integration_update_entity).state == "off"

    assert _info_about(caplog, repository.data.full_name) == [
        f"{repository.string} can not be reached on GitHub: no route to host",
        f"{repository.string} can be reached on GitHub again",
    ]


async def test_update_entity_follows_the_repository_page(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    response_mocker: MarketplaceResponses,
    integration_update_entity: str,
) -> None:
    """Test the update entity learns what the repository page fetched from GitHub."""
    assert hass.states.get(integration_update_entity).state == "off"
    url = f"https://api.github.com/repos/{REPOSITORY_INTEGRATION}/releases"
    response_mocker.add(
        url,
        mocked_response(
            url,
            json_content=[
                {
                    "tag_name": version,
                    "name": version,
                    "body": "",
                    "prerelease": False,
                    "draft": False,
                    "assets": [],
                }
                for version in ("2.0.0", "1.0.0")
            ],
        ),
    )
    client = await hass_ws_client(hass)

    await client.send_json_auto_id(
        {
            "type": "marketplace/repository/info",
            "repository_id": REPOSITORY_INTEGRATION_ID,
        }
    )
    response = await client.receive_json()

    assert response["success"]
    assert response["result"]["available_version"] == "2.0.0"
    state = hass.states.get(integration_update_entity)
    assert state.state == "on"
    assert state.attributes["latest_version"] == "2.0.0"


@pytest.mark.usefixtures("stored_repositories")
async def test_update_device_info(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the device an installed repository is represented by."""
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    entity_entry = entity_registry.async_get("update.basic_integration")
    assert entity_entry is not None
    assert device_registry.async_get(entity_entry.device_id) == snapshot


async def test_update_entity_becomes_unavailable(
    hass: HomeAssistant, marketplace: MarketplaceManager, integration_update_entity: str
) -> None:
    """Test that removing a repository makes its update entity unavailable."""
    assert hass.states.get(integration_update_entity).state == "off"

    repository = get_marketplace(hass).repositories.get_by_id(REPOSITORY_INTEGRATION_ID)
    repository.data.installed = False
    repository.data.last_fetched = None
    get_marketplace(hass).coordinators[
        repository.data.category
    ].async_update_listeners()
    await hass.async_block_till_done()

    assert hass.states.get(integration_update_entity).state == "unavailable"


async def test_update_entity_picture(
    hass: HomeAssistant, integration_update_entity: str
) -> None:
    """Test that an integration is pictured by its brand icon."""
    state = hass.states.get(integration_update_entity)

    assert (
        state.attributes["entity_picture"] == "/api/brands/integration/example/icon.png"
    )


@pytest.mark.parametrize(
    "category_test_data",
    category_test_data_parametrized(categories=["plugin"]),
)
@pytest.mark.usefixtures("installed_repository")
async def test_update_entity_picture_for_other_categories(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    category_test_data: CategoryTestData,
) -> None:
    """Test that only integrations get a brand icon."""
    entity_id = entity_registry.async_get_entity_id(
        Platform.UPDATE, DOMAIN, category_test_data["id"]
    )

    assert "entity_picture" not in hass.states.get(entity_id).attributes


async def test_update_entity_release_summary(
    hass: HomeAssistant, marketplace: MarketplaceManager, integration_update_entity: str
) -> None:
    """Test a pending restart is left to the translated repair issue."""
    repository = get_marketplace(hass).repositories.get_by_id(REPOSITORY_INTEGRATION_ID)
    repository.pending_restart = True
    repository.data.last_fetched = None
    get_marketplace(hass).coordinators[
        repository.data.category
    ].async_update_listeners()
    await hass.async_block_till_done()

    assert (
        hass.states.get(integration_update_entity).attributes["release_summary"] is None
    )


async def test_update_entity_install_progress(
    hass: HomeAssistant, integration_update_entity: str
) -> None:
    """Test that an install reports its progress on the update entity."""
    assert hass.states.get(integration_update_entity).attributes["in_progress"] is False

    async_dispatcher_send(
        hass,
        MarketplaceSignal.REPOSITORY_INSTALL_PROGRESS,
        {"repository": REPOSITORY_INTEGRATION, "progress": 40},
    )
    await hass.async_block_till_done()

    attributes = hass.states.get(integration_update_entity).attributes
    assert attributes["in_progress"] is True
    assert attributes["update_percentage"] == 40

    async_dispatcher_send(
        hass,
        MarketplaceSignal.REPOSITORY_INSTALL_PROGRESS,
        {"repository": REPOSITORY_INTEGRATION, "progress": False},
    )
    await hass.async_block_till_done()

    attributes = hass.states.get(integration_update_entity).attributes
    assert attributes["in_progress"] is False
    assert attributes["update_percentage"] is None


async def test_update_entity_ignores_other_repositories(
    hass: HomeAssistant, integration_update_entity: str
) -> None:
    """Test that the progress of another install is ignored."""
    async_dispatcher_send(
        hass,
        MarketplaceSignal.REPOSITORY_INSTALL_PROGRESS,
        {"repository": "other/repository", "progress": 40},
    )
    await hass.async_block_till_done()

    assert hass.states.get(integration_update_entity).attributes["in_progress"] is False


@pytest.mark.parametrize("category_test_data", category_test_data_parametrized())
async def test_install(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    entity_registry: er.EntityRegistry,
    installed_repository: Repository,
    category_test_data: CategoryTestData,
) -> None:
    """Test installing a specific version through the update entity."""
    entity_id = entity_registry.async_get_entity_id(
        Platform.UPDATE, DOMAIN, category_test_data["id"]
    )

    await hass.services.async_call(
        UPDATE_DOMAIN,
        UpdateService.INSTALL,
        {
            TargetKey.ENTITY_ID: entity_id,
            UpdateServiceArgument.VERSION: category_test_data["version_update"],
        },
        blocking=True,
    )

    assert (
        installed_repository.data.installed_version
        == category_test_data["version_update"]
    )

    # Stored right away, a restart before the next write keeps the new version
    stored = hass_storage[f"{DOMAIN}.repositories"]["data"][category_test_data["id"]]
    assert stored["version_installed"] == category_test_data["version_update"]


@pytest.mark.parametrize("github_token", [None])
@pytest.mark.parametrize("category_test_data", category_test_data_parametrized())
async def test_install_update_from_the_catalog(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    installed_repository: Repository,
    aioclient_mock: AiohttpClientMocker,
    category_test_data: CategoryTestData,
    snapshot: SnapshotAssertion,
) -> None:
    """Test installing the update the catalog announces skips the GitHub API."""
    entity_id = entity_registry.async_get_entity_id(
        Platform.UPDATE, DOMAIN, category_test_data["id"]
    )
    installed_repository.data.last_version = category_test_data["version_update"]
    aioclient_mock.mock_calls.clear()

    await hass.services.async_call(
        UPDATE_DOMAIN,
        UpdateService.INSTALL,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )

    assert (
        installed_repository.data.installed_version
        == category_test_data["version_update"]
    )
    assert not github_api_calls(aioclient_mock)
    assert_api_usage(aioclient_mock, snapshot)

    state = hass.states.get(entity_id)
    assert state.attributes["installed_version"] == category_test_data["version_update"]
    assert state.attributes["latest_version"] == category_test_data["version_update"]


@pytest.mark.parametrize(
    "category_test_data",
    category_test_data_parametrized(categories=[RepositoryCategory.INTEGRATION]),
)
async def test_install_newest_commit_of_a_custom_repository(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    installed_repository: Repository,
    aioclient_mock: AiohttpClientMocker,
    response_mocker: MarketplaceResponses,
    config_dir: Path,
    category_test_data: CategoryTestData,
) -> None:
    """Test a repository without releases updates to what its branch holds."""
    branch_archive = (
        "https://github.com/hacs-test-org/integration-basic/archive/refs/heads/main.zip"
    )
    recorded = Path(__file__).parent.joinpath(
        "fixtures/proxy/github.com/hacs-test-org/integration-basic"
        "/archive/refs/tags/1.0.0.zip"
    )
    response_mocker.add(
        branch_archive, mocked_response(branch_archive, content=recorded.read_bytes())
    )
    entity_id = entity_registry.async_get_entity_id(
        Platform.UPDATE, DOMAIN, category_test_data["id"]
    )
    marketplace = get_marketplace(hass)
    data = installed_repository.data
    data.releases = False
    data.last_version = None
    data.installed_version = None
    data.installed_commit = "1234abc"
    data.last_commit = "7fd1a60"
    data.default_branch = "main"
    # What the patched update_repository resolves the content to
    installed_repository.content.path.remote = "custom_components/example"
    aioclient_mock.mock_calls.clear()

    with (
        patch.object(marketplace.repositories, "is_default", return_value=False),
        patch.object(installed_repository, "update_repository"),
    ):
        await hass.services.async_call(
            UPDATE_DOMAIN,
            UpdateService.INSTALL,
            {TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )

    requested = [str(call[1]) for call in aioclient_mock.mock_calls]
    assert not [url for url in requested if "7fd1a60" in url]
    assert branch_archive in requested
    assert data.installed_commit == "7fd1a60"
    assert data.installed_version is None


@pytest.mark.parametrize("github_token", [None])
@pytest.mark.parametrize("category_test_data", category_test_data_parametrized())
async def test_install_update_of_a_custom_repository(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    installed_repository: Repository,
    aioclient_mock: AiohttpClientMocker,
    category_test_data: CategoryTestData,
    snapshot: SnapshotAssertion,
) -> None:
    """Test an update of a repository outside the catalog uses the GitHub API."""
    entity_id = entity_registry.async_get_entity_id(
        Platform.UPDATE, DOMAIN, category_test_data["id"]
    )
    marketplace = get_marketplace(hass)
    installed_repository.data.last_version = category_test_data["version_update"]
    aioclient_mock.mock_calls.clear()

    with patch.object(marketplace.repositories, "is_default", return_value=False):
        await hass.services.async_call(
            UPDATE_DOMAIN,
            UpdateService.INSTALL,
            {TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )

    assert (
        installed_repository.data.installed_version
        == category_test_data["version_update"]
    )
    assert github_api_calls(aioclient_mock)
    assert_api_usage(aioclient_mock, snapshot)


@pytest.mark.parametrize("github_token", [None])
@pytest.mark.parametrize(
    "category_test_data",
    category_test_data_parametrized(categories=[RepositoryCategory.TEMPLATE]),
)
async def test_template_update_writes_only_the_template(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    installed_repository: Repository,
    category_test_data: CategoryTestData,
) -> None:
    """Test a template update writes its file, not the rest of the repository."""
    entity_id = entity_registry.async_get_entity_id(
        Platform.UPDATE, DOMAIN, category_test_data["id"]
    )
    installed_repository.data.last_version = category_test_data["version_update"]
    # Stored before template file names were
    installed_repository.data.file_name = ""

    with patch.object(
        get_marketplace(hass).repositories, "is_default", return_value=False
    ):
        await hass.services.async_call(
            UPDATE_DOMAIN,
            UpdateService.INSTALL,
            {TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )

    assert sorted(
        path.name for path in Path(installed_repository.localpath).iterdir()
    ) == ["example.jinja"]


async def test_install_already_installed_version(
    hass: HomeAssistant, integration_update_entity: str
) -> None:
    """Test installing the version that is already there."""
    with pytest.raises(
        ServiceValidationError,
        match=re.escape(
            f"Version 1.0.0 of {REPOSITORY_INTEGRATION} is already installed"
        ),
    ):
        await hass.services.async_call(
            UPDATE_DOMAIN,
            UpdateService.INSTALL,
            {
                TargetKey.ENTITY_ID: integration_update_entity,
                UpdateServiceArgument.VERSION: "1.0.0",
            },
            blocking=True,
        )


async def test_install_refuses_a_version_that_is_a_path(
    hass: HomeAssistant, integration_update_entity: str
) -> None:
    """Test the version of an install can not point at another repository."""
    with pytest.raises(ServiceValidationError, match="not a version"):
        await hass.services.async_call(
            UPDATE_DOMAIN,
            UpdateService.INSTALL,
            {
                TargetKey.ENTITY_ID: integration_update_entity,
                UpdateServiceArgument.VERSION: "../../other/repo/archive/refs/heads/main",
            },
            blocking=True,
        )


async def test_install_without_an_update(
    hass: HomeAssistant, integration_update_entity: str
) -> None:
    """Test installing when the installed version is the latest one."""
    with pytest.raises(
        HomeAssistantError,
        match=f"No update available for {integration_update_entity}",
    ):
        await hass.services.async_call(
            UPDATE_DOMAIN,
            UpdateService.INSTALL,
            {TargetKey.ENTITY_ID: integration_update_entity},
            blocking=True,
        )


async def test_install_failure_without_its_own_message(
    hass: HomeAssistant, integration_update_entity: str
) -> None:
    """Test an error that says nothing translated is named as a failed install."""
    repository = get_marketplace(hass).repositories.get_by_id(REPOSITORY_INTEGRATION_ID)

    with (
        patch.object(
            repository,
            "async_install_repository",
            side_effect=MarketplaceError("the disk made a noise"),
        ),
        pytest.raises(HomeAssistantError) as exc_info,
    ):
        await hass.services.async_call(
            UPDATE_DOMAIN,
            UpdateService.INSTALL,
            {
                TargetKey.ENTITY_ID: integration_update_entity,
                UpdateServiceArgument.VERSION: "2.0.0",
            },
            blocking=True,
        )

    assert exc_info.value.translation_key == "install_failed"
    assert exc_info.value.translation_placeholders == {
        "error": "the disk made a noise",
        "repository": REPOSITORY_INTEGRATION,
    }


async def test_install_version_without_a_manifest(
    hass: HomeAssistant,
    integration_update_entity: str,
    response_mocker: MarketplaceResponses,
) -> None:
    """Test installing a version that carries no hacs.json."""
    url = f"https://raw.githubusercontent.com/{REPOSITORY_INTEGRATION}/3.0.0/hacs.json"
    response_mocker.add(
        url, mocked_response(url, status=HTTPStatus.NOT_FOUND), keep=True
    )

    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            UPDATE_DOMAIN,
            UpdateService.INSTALL,
            {
                TargetKey.ENTITY_ID: integration_update_entity,
                UpdateServiceArgument.VERSION: "3.0.0",
            },
            blocking=True,
        )

    assert exc_info.value.translation_key == "version_without_repository_manifest"


async def test_install_version_with_an_unreadable_manifest(
    hass: HomeAssistant,
    integration_update_entity: str,
    response_mocker: MarketplaceResponses,
) -> None:
    """Test a hacs.json that can not be downloaded is not reported as missing."""
    url = f"https://raw.githubusercontent.com/{REPOSITORY_INTEGRATION}/3.0.0/hacs.json"
    response_mocker.add(
        url, mocked_response(url, status=HTTPStatus.SERVICE_UNAVAILABLE), keep=True
    )

    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            UPDATE_DOMAIN,
            UpdateService.INSTALL,
            {
                TargetKey.ENTITY_ID: integration_update_entity,
                UpdateServiceArgument.VERSION: "3.0.0",
            },
            blocking=True,
        )

    assert exc_info.value.translation_key == "version_repository_manifest_status"
    assert exc_info.value.translation_placeholders == {
        "repository": REPOSITORY_INTEGRATION,
        "version": "3.0.0",
        "url": url,
        "status": "503",
    }


async def test_install_version_requiring_a_newer_core(
    hass: HomeAssistant,
    integration_update_entity: str,
    response_mocker: MarketplaceResponses,
) -> None:
    """Test installing a version that needs a newer Home Assistant."""
    url = f"https://raw.githubusercontent.com/{REPOSITORY_INTEGRATION}/3.0.0/hacs.json"
    response_mocker.add(
        url,
        mocked_response(
            url, content=json.dumps({"homeassistant": "9999.99.99"}).encode()
        ),
        keep=True,
    )

    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            UPDATE_DOMAIN,
            UpdateService.INSTALL,
            {
                TargetKey.ENTITY_ID: integration_update_entity,
                UpdateServiceArgument.VERSION: "3.0.0",
            },
            blocking=True,
        )

    assert exc_info.value.translation_key == "requires_newer_home_assistant"


@pytest.mark.parametrize("github_token", [None])
async def test_install_catalog_update_requiring_a_newer_core(
    hass: HomeAssistant,
    integration_update_entity: str,
    response_mocker: MarketplaceResponses,
) -> None:
    """Test the update the catalog announces is refused when it needs a newer core."""
    repository = get_marketplace(hass).repositories.get_by_id(REPOSITORY_INTEGRATION_ID)
    repository.data.last_version = "2.0.0"
    # The catalog leaves the minimum version out of the manifest it carries
    assert repository.repository_manifest.homeassistant is None
    url = f"https://raw.githubusercontent.com/{REPOSITORY_INTEGRATION}/2.0.0/hacs.json"
    response_mocker.add(
        url,
        mocked_response(
            url, content=json.dumps({"homeassistant": "9999.99.99"}).encode()
        ),
        keep=True,
    )

    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            UPDATE_DOMAIN,
            UpdateService.INSTALL,
            {TargetKey.ENTITY_ID: integration_update_entity},
            blocking=True,
        )

    assert exc_info.value.translation_key == "requires_newer_home_assistant"
    assert repository.data.installed_version == "1.0.0"


async def test_install_download_failure(
    hass: HomeAssistant,
    integration_update_entity: str,
    response_mocker: MarketplaceResponses,
) -> None:
    """Test a version that can not be downloaded."""
    for url in (
        f"https://github.com/{REPOSITORY_INTEGRATION}/archive/refs/tags/2.0.0.zip",
        f"https://github.com/{REPOSITORY_INTEGRATION}/archive/refs/heads/2.0.0.zip",
        # The file by file download that follows a failed archive
        f"https://raw.githubusercontent.com/{REPOSITORY_INTEGRATION}/1.0.0"
        "/custom_components/example/manifest.json",
    ):
        response_mocker.add(
            url,
            mocked_response(url, status=HTTPStatus.SERVICE_UNAVAILABLE),
            keep=True,
        )

    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            UPDATE_DOMAIN,
            UpdateService.INSTALL,
            {
                TargetKey.ENTITY_ID: integration_update_entity,
                UpdateServiceArgument.VERSION: "2.0.0",
            },
            blocking=True,
        )

    assert exc_info.value.translation_key == "install_checks_failed"


async def test_release_notes(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    integration_update_entity: str,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the release notes shown for an available update."""
    repository = get_marketplace(hass).repositories.get_by_id(REPOSITORY_INTEGRATION_ID)
    repository.data.installed_version = "0.9.0"

    client = await hass_ws_client(hass)

    await client.send_json_auto_id(
        {"type": "update/release_notes", "entity_id": integration_update_entity}
    )
    response = await client.receive_json()

    assert response["success"]
    assert response["result"]["release_notes"] == snapshot


async def test_release_notes_while_pending_restart(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    integration_update_entity: str,
) -> None:
    """Test that a repository waiting for a restart has no release notes."""
    get_marketplace(hass).repositories.get_by_id(
        REPOSITORY_INTEGRATION_ID
    ).pending_restart = True

    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {"type": "update/release_notes", "entity_id": integration_update_entity}
    )
    response = await client.receive_json()

    assert response["success"]
    assert response["result"]["release_notes"] is None


@pytest.mark.parametrize("github_token", [None])
async def test_install_without_github(
    hass: HomeAssistant, integration_update_entity: str
) -> None:
    """Test installing an update works without a GitHub connection."""
    marketplace = get_marketplace(hass)

    await hass.services.async_call(
        UPDATE_DOMAIN,
        UpdateService.INSTALL,
        {
            TargetKey.ENTITY_ID: integration_update_entity,
            UpdateServiceArgument.VERSION: "2.0.0",
        },
        blocking=True,
    )

    repository = marketplace.repositories.get_by_id(REPOSITORY_INTEGRATION_ID)
    assert repository.data.installed_version == "2.0.0"
    assert not marketplace.system.disabled


@pytest.mark.parametrize("config_entry_source", [SOURCE_SYSTEM])
@pytest.mark.parametrize("warning_accepted", [None])
async def test_install_needs_accepted_warning(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    integration_update_entity: str,
) -> None:
    """Test an install without a user is refused until someone accepts the warning."""
    marketplace = get_marketplace(hass)
    assert CONF_WARNING_ACCEPTED not in marketplace.configuration.config_entry.data

    with pytest.raises(
        ServiceValidationError,
        match="Go to Settings > Marketplace to review and accept the warning",
    ):
        await hass.services.async_call(
            UPDATE_DOMAIN,
            UpdateService.INSTALL,
            {
                TargetKey.ENTITY_ID: integration_update_entity,
                UpdateServiceArgument.VERSION: "2.0.0",
            },
            blocking=True,
        )

    repository = marketplace.repositories.get_by_id(REPOSITORY_INTEGRATION_ID)
    assert repository.data.installed_version == "1.0.0"

    client = await hass_ws_client(hass)
    await client.send_json_auto_id({"type": "marketplace/warning/accept"})
    assert (await client.receive_json())["success"]

    await hass.services.async_call(
        UPDATE_DOMAIN,
        UpdateService.INSTALL,
        {
            TargetKey.ENTITY_ID: integration_update_entity,
            UpdateServiceArgument.VERSION: "2.0.0",
        },
        blocking=True,
    )

    assert repository.data.installed_version == "2.0.0"


async def test_install_needs_warning_accepted_by_caller(
    hass: HomeAssistant,
    hass_admin_user: MockUser,
    second_admin_user: User,
    integration_update_entity: str,
) -> None:
    """Test a user installing an update needs to have accepted the warning."""
    marketplace = get_marketplace(hass)
    repository = marketplace.repositories.get_by_id(REPOSITORY_INTEGRATION_ID)

    with pytest.raises(
        ServiceValidationError,
        match="Go to Settings > Marketplace to review and accept the warning",
    ):
        await hass.services.async_call(
            UPDATE_DOMAIN,
            UpdateService.INSTALL,
            {
                TargetKey.ENTITY_ID: integration_update_entity,
                UpdateServiceArgument.VERSION: "2.0.0",
            },
            blocking=True,
            context=Context(user_id=second_admin_user.id),
        )

    assert repository.data.installed_version == "1.0.0"

    await hass.services.async_call(
        UPDATE_DOMAIN,
        UpdateService.INSTALL,
        {
            TargetKey.ENTITY_ID: integration_update_entity,
            UpdateServiceArgument.VERSION: "2.0.0",
        },
        blocking=True,
        context=Context(user_id=hass_admin_user.id),
    )

    assert repository.data.installed_version == "2.0.0"


@pytest.mark.parametrize(
    "status",
    [
        pytest.param(HTTPStatus.FORBIDDEN, id="403"),
        pytest.param(HTTPStatus.TOO_MANY_REQUESTS, id="429"),
    ],
)
@pytest.mark.parametrize("github_token", [None])
async def test_install_rate_limited_without_github(
    hass: HomeAssistant,
    integration_update_entity: str,
    response_mocker: MarketplaceResponses,
    status: HTTPStatus,
) -> None:
    """Test running out of anonymous requests fails the install clearly."""
    marketplace = get_marketplace(hass)
    url = f"https://api.github.com/repos/{REPOSITORY_INTEGRATION}"
    response_mocker.add(
        url,
        mocked_response(
            url,
            status=status,
            json_content={"message": "API rate limit exceeded for 127.0.0.1."},
        ),
        keep=True,
    )

    with pytest.raises(
        HomeAssistantError,
        match=(
            "GitHub limits how often the Marketplace can reach it without a "
            "GitHub connection"
        ),
    ):
        await hass.services.async_call(
            UPDATE_DOMAIN,
            UpdateService.INSTALL,
            {
                TargetKey.ENTITY_ID: integration_update_entity,
                UpdateServiceArgument.VERSION: "2.0.0",
            },
            blocking=True,
        )
    await hass.async_block_till_done()

    repository = marketplace.repositories.get_by_id(REPOSITORY_INTEGRATION_ID)
    assert repository.data.installed_version == "1.0.0"
    assert not marketplace.system.disabled
    assert not hass.config_entries.flow.async_progress_by_handler(DOMAIN)


@pytest.mark.parametrize("github_token", [None])
async def test_latest_version_without_github(
    hass: HomeAssistant, integration_update_entity: str
) -> None:
    """Test the latest version comes from the catalog without an account."""
    state = hass.states.get(integration_update_entity)

    assert state.attributes["installed_version"] == "1.0.0"
    assert state.attributes["latest_version"] == "1.0.0"


@pytest.mark.parametrize("github_token", [None])
async def test_release_notes_rate_limited_without_github(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    integration_update_entity: str,
    response_mocker: MarketplaceResponses,
) -> None:
    """Test the release notes fall back to what is known when rate limited."""
    marketplace = get_marketplace(hass)
    repository = marketplace.repositories.get_by_id(REPOSITORY_INTEGRATION_ID)
    repository.data.published_tags = []

    url = f"https://api.github.com/repos/{REPOSITORY_INTEGRATION}/releases"
    response_mocker.add(
        url,
        mocked_response(
            url,
            status=HTTPStatus.FORBIDDEN,
            json_content={"message": "API rate limit exceeded for 127.0.0.1."},
        ),
    )
    client = await hass_ws_client(hass)

    await client.send_json_auto_id(
        {"type": "update/release_notes", "entity_id": integration_update_entity}
    )
    response = await client.receive_json()

    assert response["success"]
    assert response["result"]["release_notes"] == ""
    assert not marketplace.system.disabled


async def test_release_notes_stop_at_the_version_on_offer(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    integration_update_entity: str,
    response_mocker: MarketplaceResponses,
) -> None:
    """Test a newer release on GitHub changes neither the notes nor the update."""
    repository = get_marketplace(hass).repositories.get_by_id(REPOSITORY_INTEGRATION_ID)
    repository.data.installed_version = "1.0.0"
    repository.data.last_version = "2.0.0"
    repository.data.published_tags = []
    url = f"https://api.github.com/repos/{REPOSITORY_INTEGRATION}/releases"
    response_mocker.add(
        url,
        mocked_response(
            url,
            json_content=[
                {
                    "tag_name": version,
                    "name": version,
                    "body": f"What {version} brings",
                    "prerelease": False,
                    "draft": False,
                    "assets": [],
                }
                for version in ("3.0.0", "2.0.0", "1.0.0")
            ],
        ),
    )
    client = await hass_ws_client(hass)

    await client.send_json_auto_id(
        {"type": "update/release_notes", "entity_id": integration_update_entity}
    )
    response = await client.receive_json()

    assert "What 2.0.0 brings" in response["result"]["release_notes"]
    assert "3.0.0" not in response["result"]["release_notes"]
    assert repository.data.last_version == "2.0.0"


def test_release_url_points_at_the_release(marketplace: MarketplaceManager) -> None:
    """Test the link goes to the page of the release, not the release list."""
    repository = marketplace.repositories.get_by_id(REPOSITORY_INTEGRATION_ID)
    repository.data.releases = True
    repository.data.last_version = "2.0.0"
    entity = RepositoryUpdateEntity(marketplace, repository)

    assert entity.release_url == (
        f"https://github.com/{REPOSITORY_INTEGRATION}/releases/tag/2.0.0"
    )


@pytest.fixture
async def update_entities(
    hass: HomeAssistant,
    marketplace: MarketplaceManager,
    entity_registry: er.EntityRegistry,
) -> list[str]:
    """Return the update entities of an installed integration and plugin."""
    for repository_id in (REPOSITORY_INTEGRATION_ID, REPOSITORY_PLUGIN_ID):
        repository = marketplace.repositories.get_by_id(repository_id)
        repository.data.installed = True
        Path(repository.localpath).mkdir(parents=True, exist_ok=True)

    await hass.config_entries.async_reload(
        marketplace.configuration.config_entry.entry_id
    )
    await async_setup_component(hass, HOME_ASSISTANT_DOMAIN, {})
    await hass.async_block_till_done()

    return [
        entity_registry.async_get_entity_id(Platform.UPDATE, DOMAIN, repository_id)
        for repository_id in (REPOSITORY_INTEGRATION_ID, REPOSITORY_PLUGIN_ID)
    ]


async def _check_for_updates(hass: HomeAssistant, entity_ids: list[str]) -> None:
    """Ask for updates the way the Updates page does."""
    await hass.services.async_call(
        HOME_ASSISTANT_DOMAIN,
        HomeAssistantService.UPDATE_ENTITY,
        {TargetKey.ENTITY_ID: entity_ids},
        blocking=True,
    )


@pytest.mark.parametrize(
    "disabled_reason",
    [
        pytest.param(None, id="running"),
        # Paused only to keep a reserve of requests, GitHub did not refuse
        pytest.param(DisabledReason.RATE_LIMIT, id="paused_for_the_reserve"),
    ],
)
async def test_check_for_updates_refreshes_every_repository(
    hass: HomeAssistant,
    update_entities: list[str],
    disabled_reason: DisabledReason | None,
) -> None:
    """Test checking for updates refreshes each installed repository."""
    marketplace = get_marketplace(hass)
    marketplace.system.disabled_reason = disabled_reason
    integration = marketplace.repositories.get_by_id(REPOSITORY_INTEGRATION_ID)
    plugin = marketplace.repositories.get_by_id(REPOSITORY_PLUGIN_ID)

    with (
        patch.object(integration, "update_repository") as update_integration,
        patch.object(plugin, "update_repository") as update_plugin,
    ):
        await _check_for_updates(hass, update_entities)

    for update in (update_integration, update_plugin):
        assert update.call_args.kwargs == {"ignore_issues": True, "force": True}


@pytest.mark.parametrize(
    "error",
    [
        pytest.param(MarketplaceError("boom"), id="marketplace_error"),
        # A manifest that is no JSON object
        pytest.param(ValueError("not an object"), id="value_error"),
    ],
)
async def test_check_for_updates_carries_on_after_a_failure(
    hass: HomeAssistant,
    update_entities: list[str],
    caplog: pytest.LogCaptureFixture,
    error: Exception,
) -> None:
    """Test a repository that fails to refresh leaves the others refreshing."""
    marketplace = get_marketplace(hass)
    integration = marketplace.repositories.get_by_id(REPOSITORY_INTEGRATION_ID)
    plugin = marketplace.repositories.get_by_id(REPOSITORY_PLUGIN_ID)

    with (
        patch.object(integration, "update_repository", side_effect=error),
        patch.object(plugin, "update_repository") as update_plugin,
    ):
        await _check_for_updates(hass, update_entities)

    update_plugin.assert_called_once()
    assert f"{integration.string} {error}" in caplog.text


@pytest.mark.parametrize(
    "github_token",
    [pytest.param(None, id="anonymous"), pytest.param(TOKEN, id="connected")],
)
async def test_check_for_updates_stops_at_github_refusal(
    hass: HomeAssistant,
    update_entities: list[str],
    response_mocker: MarketplaceResponses,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test GitHub refusing the first repository leaves the rest until it resets."""
    for repository in (REPOSITORY_INTEGRATION, REPOSITORY_PLUGIN):
        url = f"https://api.github.com/repos/{repository}"
        response_mocker.add(
            url,
            mocked_response(
                url,
                status=HTTPStatus.FORBIDDEN,
                json_content={"message": "API rate limit exceeded for 127.0.0.1."},
            ),
            keep=True,
        )

    def asked_github() -> list[str]:
        # The rate limit check of a connected account asks GitHub too
        return [
            url.path
            for url in github_api_calls(aioclient_mock)[calls_before:]
            if url.parts[1] == "repos"
        ]

    calls_before = len(github_api_calls(aioclient_mock))
    await _check_for_updates(hass, update_entities)
    # The refused request was the last, no releases, tree or other repository
    assert len(asked_github()) == 1
    # Refused, not unreachable
    assert not any(
        get_marketplace(hass).repositories.get_by_id(repository_id).unreachable
        for repository_id in (REPOSITORY_INTEGRATION_ID, REPOSITORY_PLUGIN_ID)
    )
    # Told at info once, not as an error of the repository
    assert not [
        r
        for r in caplog.records
        if r.levelno >= logging.ERROR and r.filename == "update.py"
    ]

    calls_before = len(github_api_calls(aioclient_mock))
    await _check_for_updates(hass, update_entities)
    assert not asked_github()

    # The limit has reset by the next hour
    freezer.tick(GITHUB_RATE_LIMIT_WINDOW)
    calls_before = len(github_api_calls(aioclient_mock))
    await _check_for_updates(hass, update_entities)
    assert len(asked_github()) == 1


@pytest.mark.parametrize("github_token", [TOKEN])
@pytest.mark.parametrize(
    ("refused", "requested", "releases_kept"),
    [
        pytest.param("releases", ["releases"], True, id="releases"),
        # The releases were read before the tree was refused
        pytest.param(
            "git/trees/1.0.0?recursive=true",
            ["releases", "git/trees/1.0.0"],
            False,
            id="tree",
        ),
    ],
)
async def test_check_for_updates_stops_at_a_refusal(
    hass: HomeAssistant,
    update_entities: list[str],
    response_mocker: MarketplaceResponses,
    aioclient_mock: AiohttpClientMocker,
    caplog: pytest.LogCaptureFixture,
    refused: str,
    requested: list[str],
    releases_kept: bool,
) -> None:
    """Test GitHub refusing a request of a connected account stops the refresh."""
    for repository in (REPOSITORY_INTEGRATION, REPOSITORY_PLUGIN):
        url = f"https://api.github.com/repos/{repository}/{refused}"
        response_mocker.add(
            url,
            mocked_response(
                url,
                status=HTTPStatus.FORBIDDEN,
                json_content={"message": "API rate limit exceeded for 127.0.0.1."},
            ),
            keep=True,
        )
    marketplace = get_marketplace(hass)
    integration = marketplace.repositories.get_by_id(REPOSITORY_INTEGRATION_ID)
    plugin = marketplace.repositories.get_by_id(REPOSITORY_PLUGIN_ID)
    releases_before = integration.data.releases
    version_before = integration.data.last_version

    calls_before = len(github_api_calls(aioclient_mock))
    await _check_for_updates(hass, update_entities)

    # Up to the refused request, no files or other repository after it
    assert [
        url.path
        for url in github_api_calls(aioclient_mock)[calls_before:]
        if url.parts[1] == "repos"
    ] == [
        f"/repos/{REPOSITORY_INTEGRATION}",
        *(f"/repos/{REPOSITORY_INTEGRATION}/{path}" for path in requested),
    ]
    assert marketplace.github_refused_at is not None
    assert (
        integration.data.releases == releases_before
        and integration.data.last_version == version_before
    ) is releases_kept
    assert f"{integration.string} GitHub refused the request for the rate limit" in (
        caplog.text
    )
    # The skipped repository says why at debug level
    assert f"{plugin.string} Not refreshed, GitHub refused a request" in caplog.text


async def test_check_for_updates_after_the_rate_limit_lifted(
    hass: HomeAssistant, update_entities: list[str]
) -> None:
    """Test the rate limit check finding requests left lets refreshes go on."""
    marketplace = get_marketplace(hass)
    marketplace.github_refused_at = dt_util.utcnow()
    marketplace.disable(DisabledReason.RATE_LIMIT)
    integration = marketplace.repositories.get_by_id(REPOSITORY_INTEGRATION_ID)

    with patch.object(integration, "update_repository") as update_integration:
        await _check_for_updates(hass, update_entities[:1])
        update_integration.assert_not_called()

        marketplace.enable()
        await _check_for_updates(hass, update_entities[:1])
        update_integration.assert_called_once()


async def test_check_for_updates_waits_for_an_install(
    hass: HomeAssistant, update_entities: list[str]
) -> None:
    """Test a refresh waits until a running install has written its files."""
    marketplace = get_marketplace(hass)
    integration = marketplace.repositories.get_by_id(REPOSITORY_INTEGRATION_ID)

    with patch.object(integration, "update_repository") as update_integration:
        # An install holds the lock while it reads the archive it downloaded
        async with marketplace.filesystem_lock:
            check = hass.async_create_task(
                _check_for_updates(hass, update_entities[:1])
            )
            await asyncio.sleep(0)
            update_integration.assert_not_called()

        await check
        update_integration.assert_called_once()


async def test_check_for_updates_while_github_is_unreachable(
    hass: HomeAssistant,
    update_entities: list[str],
    response_mocker: MarketplaceResponses,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test GitHub being unreachable is told once, not on every check."""
    # Fetched once, so the repository object of the last check is at hand
    await _check_for_updates(hass, update_entities)
    caplog.clear()

    def unreachable(url: str) -> AiohttpClientMockResponse | None:
        if URL(url).host != "api.github.com":
            return None
        return AiohttpClientMockResponse("get", URL(url), exc=ClientError())

    with patch.object(response_mocker, "pop", unreachable):
        for _ in range(2):
            await _check_for_updates(hass, update_entities)

    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]
    told = [
        r.getMessage()
        for r in caplog.records
        if r.levelno == logging.INFO and "can not be reached" in r.getMessage()
    ]
    assert len(told) == len(update_entities)
