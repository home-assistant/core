"""Tests for the Marketplace LLM tools."""

from typing import Any
from unittest.mock import AsyncMock, PropertyMock, patch

import probatio
import pytest
from pytest_homeassistant.common import MockConfigEntry, MockUser
from syrupy.assertion import SnapshotAssertion

from homeassistant.auth.models import User
from homeassistant.components.marketplace.base import MarketplaceManager
from homeassistant.components.marketplace.const import (
    DOMAIN,
    SIGNAL_REPOSITORY_INSTALLED,
)
from homeassistant.components.marketplace.exceptions import MarketplaceError
from homeassistant.components.marketplace.repositories.base import Repository
from homeassistant.components.marketplace.utils.storage import async_save_to_storage
from homeassistant.core import Context, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import llm
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.setup import async_setup_component

from .const import (
    REPOSITORY_INTEGRATION,
    REPOSITORY_INTEGRATION_ID,
    REPOSITORY_PLUGIN,
    REPOSITORY_PLUGIN_ID,
)

GET_INFO_TOOL = "marketplace__get_info"
LIST_REPOSITORIES_TOOL = "marketplace__list_repositories"
GET_REPOSITORY_TOOL = "marketplace__get_repository"
LIST_RELEASES_TOOL = "marketplace__list_releases"
LIST_REMOVED_REPOSITORIES_TOOL = "marketplace__list_removed_repositories"
INSTALL_REPOSITORY_TOOL = "marketplace__install_repository"
UNINSTALL_REPOSITORY_TOOL = "marketplace__uninstall_repository"

REPOSITORY_TEMPLATE = "hacs-test-org/template-basic"
REPOSITORY_THEME = "hacs-test-org/theme-basic"

CRITICAL_REPOSITORY = {
    "repository": "critical/repository",
    "reason": "It eats your configuration",
    "link": "https://example.com/critical",
    "acknowledged": False,
}


@pytest.fixture(autouse=True)
async def setup_llm(hass: HomeAssistant) -> None:
    """Set up the LLM integration."""
    assert await async_setup_component(hass, "llm", {})
    await hass.async_block_till_done()


async def _async_get_api(
    hass: HomeAssistant, user_id: str, api_id: str
) -> llm.APIInstance:
    """Return an LLM API."""
    llm_context = llm.LLMContext(
        platform="test",
        context=Context(user_id=user_id),
        language="*",
        assistant="conversation",
        device_id=None,
    )
    return await llm.async_get_api(hass, api_id, llm_context)


async def _async_call_tool(
    hass: HomeAssistant,
    user_id: str,
    name: str,
    args: dict[str, Any] | None = None,
) -> Any:
    """Call a tool of the Home Assistant API."""
    llm_api = await _async_get_api(hass, user_id, llm.LLM_API_HOME_ASSISTANT)
    result = await llm_api.async_call_tool(
        llm.ToolInput(tool_name=name, tool_args=args or {})
    )
    return result.data


@pytest.mark.usefixtures("init_integration")
async def test_tool_exposure(
    hass: HomeAssistant, hass_admin_user: MockUser, snapshot: SnapshotAssertion
) -> None:
    """Test the tools are only exposed on the Home Assistant API."""
    assist_api = await _async_get_api(hass, hass_admin_user.id, llm.LLM_API_ASSIST)
    assert all(tool.integration != DOMAIN for tool in assist_api.tools)

    llm_api = await _async_get_api(hass, hass_admin_user.id, llm.LLM_API_HOME_ASSISTANT)
    tools = [tool for tool in llm_api.tools if tool.integration == DOMAIN]
    assert [tool.name for tool in tools] == [
        GET_INFO_TOOL,
        LIST_REPOSITORIES_TOOL,
        GET_REPOSITORY_TOOL,
        LIST_RELEASES_TOOL,
        LIST_REMOVED_REPOSITORIES_TOOL,
        INSTALL_REPOSITORY_TOOL,
        UNINSTALL_REPOSITORY_TOOL,
    ]
    assert {
        tool.name: {
            "annotations": tool.annotations,
            "parameters": probatio.to_openapi(
                tool.parameters,
                custom_serializer=llm_api.custom_serializer,
                openapi_version="3.1.0",
            ),
        }
        for tool in tools
    } == snapshot


@pytest.mark.usefixtures("init_integration")
async def test_get_info(hass: HomeAssistant, hass_admin_user: MockUser) -> None:
    """Test the state of the Marketplace."""
    assert await _async_call_tool(hass, hass_admin_user.id, GET_INFO_TOOL) == {
        "categories": ["integration", "plugin", "template", "theme"],
        "disabled_reason": None,
        "github_connected": True,
        "has_pending_tasks": False,
        "stage": "running",
        "warning_accepted": True,
    }


@pytest.mark.parametrize("github_token", [None])
@pytest.mark.usefixtures("init_integration")
async def test_get_info_without_github_and_warning(
    hass: HomeAssistant, second_admin_user: User
) -> None:
    """Test the state without a GitHub account, for a user who did not accept."""
    result = await _async_call_tool(hass, second_admin_user.id, GET_INFO_TOOL)

    assert result["github_connected"] is False
    assert result["warning_accepted"] is False


async def test_not_loaded(
    hass: HomeAssistant, hass_admin_user: MockUser, init_integration: MockConfigEntry
) -> None:
    """Test a tool tells that the Marketplace is not loaded."""
    assert await hass.config_entries.async_unload(init_integration.entry_id)

    with pytest.raises(HomeAssistantError, match="The Marketplace is not loaded"):
        await _async_call_tool(hass, hass_admin_user.id, GET_INFO_TOOL)


@pytest.mark.usefixtures("init_integration")
async def test_list_repositories(
    hass: HomeAssistant, hass_admin_user: MockUser, snapshot: SnapshotAssertion
) -> None:
    """Test listing every repository."""
    result = await _async_call_tool(hass, hass_admin_user.id, LIST_REPOSITORIES_TOOL)

    assert result == snapshot


@pytest.mark.usefixtures("stored_repositories", "init_integration")
@pytest.mark.parametrize(
    ("args", "expected"),
    [
        pytest.param(
            {},
            [
                REPOSITORY_INTEGRATION,
                REPOSITORY_PLUGIN,
                REPOSITORY_TEMPLATE,
                REPOSITORY_THEME,
            ],
            id="installed_first",
        ),
        pytest.param(
            {"installed_only": True},
            [REPOSITORY_INTEGRATION, REPOSITORY_PLUGIN],
            id="installed_only",
        ),
        pytest.param(
            {"categories": ["plugin", "template"]},
            [REPOSITORY_PLUGIN, REPOSITORY_TEMPLATE],
            id="categories",
        ),
        pytest.param({"search": "PLUGIN-B"}, [REPOSITORY_PLUGIN], id="search_name"),
        pytest.param(
            {"search": "example"}, [REPOSITORY_INTEGRATION], id="search_domain"
        ),
        pytest.param({"search": "no such text"}, [], id="search_without_match"),
    ],
)
async def test_list_repositories_filters(
    hass: HomeAssistant,
    hass_admin_user: MockUser,
    args: dict[str, Any],
    expected: list[str],
) -> None:
    """Test the filters and the order of the list."""
    result = await _async_call_tool(
        hass, hass_admin_user.id, LIST_REPOSITORIES_TOOL, args
    )

    assert [
        repository["full_name"] for repository in result["repositories"]
    ] == expected
    assert result["truncated"] is False


@pytest.mark.usefixtures("init_integration")
async def test_list_repositories_truncated(
    hass: HomeAssistant, hass_admin_user: MockUser
) -> None:
    """Test a list that is longer than the limit."""
    with patch("homeassistant.components.marketplace.llm._MAX_REPOSITORIES", 1):
        result = await _async_call_tool(
            hass, hass_admin_user.id, LIST_REPOSITORIES_TOOL
        )

    assert len(result["repositories"]) == 1
    assert result["truncated"] is True


@pytest.mark.usefixtures("init_integration")
async def test_get_repository(
    hass: HomeAssistant, hass_admin_user: MockUser, snapshot: SnapshotAssertion
) -> None:
    """Test the details of a repository that is not installed."""
    result = await _async_call_tool(
        hass,
        hass_admin_user.id,
        GET_REPOSITORY_TOOL,
        {"repository_id": REPOSITORY_INTEGRATION_ID},
    )

    assert result == snapshot


@pytest.mark.usefixtures("stored_repositories", "init_integration")
async def test_get_repository_installed(
    hass: HomeAssistant, hass_admin_user: MockUser
) -> None:
    """Test the details of an installed repository."""
    result = await _async_call_tool(
        hass,
        hass_admin_user.id,
        GET_REPOSITORY_TOOL,
        {"repository_id": REPOSITORY_INTEGRATION_ID},
    )

    assert result["installed"] is True
    assert result["installed_version"] == "1.0.0"
    assert result["pending_update"] is True
    assert result["status"] == "pending-upgrade"
    assert result["update_entity_id"] == "update.basic_integration"


@pytest.mark.parametrize(
    "tool_name",
    [
        GET_REPOSITORY_TOOL,
        LIST_RELEASES_TOOL,
        INSTALL_REPOSITORY_TOOL,
        UNINSTALL_REPOSITORY_TOOL,
    ],
)
@pytest.mark.usefixtures("init_integration")
async def test_unknown_repository(
    hass: HomeAssistant, hass_admin_user: MockUser, tool_name: str
) -> None:
    """Test a repository the Marketplace does not know."""
    with pytest.raises(
        HomeAssistantError, match="does not know the repository with ID 999"
    ):
        await _async_call_tool(
            hass, hass_admin_user.id, tool_name, {"repository_id": "999"}
        )


@pytest.mark.usefixtures("init_integration")
async def test_list_releases(
    hass: HomeAssistant, hass_admin_user: MockUser, snapshot: SnapshotAssertion
) -> None:
    """Test listing the releases of a repository."""
    result = await _async_call_tool(
        hass,
        hass_admin_user.id,
        LIST_RELEASES_TOOL,
        {"repository_id": REPOSITORY_INTEGRATION_ID},
    )

    assert result == snapshot


@pytest.mark.parametrize(
    ("args", "expected", "truncated"),
    [
        pytest.param({}, ["removed/first", "Removed/Second"], False, id="all"),
        pytest.param({"search": "SECOND"}, ["Removed/Second"], False, id="search"),
    ],
)
async def test_list_removed_repositories(
    hass: HomeAssistant,
    hass_admin_user: MockUser,
    marketplace: MarketplaceManager,
    args: dict[str, Any],
    expected: list[str],
    truncated: bool,
) -> None:
    """Test listing the removed and the critical repositories."""
    known = {removed.repository for removed in marketplace.repositories.list_removed}
    marketplace.common.ignored_repositories.update(known)
    marketplace.repositories.removed_repository("Removed/Second")
    marketplace.repositories.removed_repository("removed/first").update_data(
        {"reason": "Gone", "removal_type": "remove", "link": "https://example.com"}
    )
    marketplace.repositories.removed_repository("removed/ignored")
    marketplace.common.ignored_repositories.add("removed/ignored")
    await async_save_to_storage(hass, "critical", [CRITICAL_REPOSITORY])

    result = await _async_call_tool(
        hass, hass_admin_user.id, LIST_REMOVED_REPOSITORIES_TOOL, args
    )

    assert [removed["repository"] for removed in result["removed"]] == expected
    assert result["truncated"] is truncated
    assert result["critical"] == [CRITICAL_REPOSITORY]


@pytest.mark.parametrize(
    ("args", "version"),
    [
        pytest.param({}, "1.0.0", id="newest"),
        pytest.param({"version": "2.0.0"}, "2.0.0", id="version"),
    ],
)
async def test_install_repository(
    hass: HomeAssistant,
    hass_admin_user: MockUser,
    marketplace: MarketplaceManager,
    args: dict[str, Any],
    version: str,
) -> None:
    """Test the first install of a repository."""
    installed: list[Repository] = []

    @callback
    def _installed(repository: Repository) -> None:
        installed.append(repository)

    async_dispatcher_connect(hass, SIGNAL_REPOSITORY_INSTALLED, _installed)

    result = await _async_call_tool(
        hass,
        hass_admin_user.id,
        INSTALL_REPOSITORY_TOOL,
        {"repository_id": REPOSITORY_INTEGRATION_ID} | args,
    )
    await hass.async_block_till_done()

    repository = marketplace.repositories.get_by_id(REPOSITORY_INTEGRATION_ID)
    assert result == {
        "id": REPOSITORY_INTEGRATION_ID,
        "full_name": REPOSITORY_INTEGRATION,
        "installed_version": version,
        "restart_required": True,
    }
    assert repository.data.installed is True
    assert installed == [repository]


async def test_install_repository_needs_the_warning(
    hass: HomeAssistant, second_admin_user: User, marketplace: MarketplaceManager
) -> None:
    """Test a user who did not accept the warning cannot install."""
    with pytest.raises(HomeAssistantError, match="accept the warning"):
        await _async_call_tool(
            hass,
            second_admin_user.id,
            INSTALL_REPOSITORY_TOOL,
            {"repository_id": REPOSITORY_INTEGRATION_ID},
        )

    repository = marketplace.repositories.get_by_id(REPOSITORY_INTEGRATION_ID)
    assert repository.data.installed is False


@pytest.mark.usefixtures("stored_repositories", "init_integration")
async def test_install_repository_already_installed(
    hass: HomeAssistant, hass_admin_user: MockUser
) -> None:
    """Test an installed repository is left to its update entity."""
    with pytest.raises(HomeAssistantError, match="is already installed"):
        await _async_call_tool(
            hass,
            hass_admin_user.id,
            INSTALL_REPOSITORY_TOOL,
            {"repository_id": REPOSITORY_INTEGRATION_ID},
        )


async def test_install_repository_invalid_version(
    hass: HomeAssistant, hass_admin_user: MockUser, marketplace: MarketplaceManager
) -> None:
    """Test a version that is a path is refused."""
    with pytest.raises(
        HomeAssistantError, match="is not a version the Marketplace can install"
    ):
        await _async_call_tool(
            hass,
            hass_admin_user.id,
            INSTALL_REPOSITORY_TOOL,
            {
                "repository_id": REPOSITORY_INTEGRATION_ID,
                "version": "../../other/repo/archive/refs/heads/main",
            },
        )

    repository = marketplace.repositories.get_by_id(REPOSITORY_INTEGRATION_ID)
    assert repository.data.installed is False


async def test_install_repository_replacing_a_built_in_not_confirmed(
    hass: HomeAssistant, hass_admin_user: MockUser, marketplace: MarketplaceManager
) -> None:
    """Test an install over a built-in integration has to be confirmed."""
    repository = marketplace.repositories.get_by_id(REPOSITORY_INTEGRATION_ID)

    with (
        patch.object(repository, "async_replaces_built_in", return_value=True),
        pytest.raises(HomeAssistantError, match="replaces the built-in"),
    ):
        await _async_call_tool(
            hass,
            hass_admin_user.id,
            INSTALL_REPOSITORY_TOOL,
            {"repository_id": REPOSITORY_INTEGRATION_ID},
        )

    assert repository.data.installed is False


async def test_install_repository_replacing_a_built_in_confirmed(
    hass: HomeAssistant, hass_admin_user: MockUser, marketplace: MarketplaceManager
) -> None:
    """Test a confirmed install over a built-in integration."""
    repository = marketplace.repositories.get_by_id(REPOSITORY_INTEGRATION_ID)

    with patch.object(repository, "async_replaces_built_in", return_value=True):
        await _async_call_tool(
            hass,
            hass_admin_user.id,
            INSTALL_REPOSITORY_TOOL,
            {
                "repository_id": REPOSITORY_INTEGRATION_ID,
                "confirm_replace_built_in": True,
            },
        )

    assert repository.data.installed is True


@pytest.mark.usefixtures("stored_repositories")
async def test_uninstall_repository(
    hass: HomeAssistant, hass_admin_user: MockUser, marketplace: MarketplaceManager
) -> None:
    """Test uninstalling a repository."""
    repository = marketplace.repositories.get_by_id(REPOSITORY_PLUGIN_ID)
    assert repository.data.installed is True

    result = await _async_call_tool(
        hass,
        hass_admin_user.id,
        UNINSTALL_REPOSITORY_TOOL,
        {"repository_id": REPOSITORY_PLUGIN_ID},
    )

    assert result == {
        "id": REPOSITORY_PLUGIN_ID,
        "full_name": REPOSITORY_PLUGIN,
        "restart_required": False,
    }
    assert repository.data.installed is False


@pytest.mark.parametrize("github_token", [None])
@pytest.mark.usefixtures("stored_repositories")
async def test_uninstall_repository_without_github(
    hass: HomeAssistant, hass_admin_user: MockUser, marketplace: MarketplaceManager
) -> None:
    """Test an uninstall without a GitHub account does not ask GitHub."""
    repository = marketplace.repositories.get_by_id(REPOSITORY_PLUGIN_ID)

    with patch.object(repository, "update_repository", AsyncMock()) as update:
        await _async_call_tool(
            hass,
            hass_admin_user.id,
            UNINSTALL_REPOSITORY_TOOL,
            {"repository_id": REPOSITORY_PLUGIN_ID},
        )

    update.assert_not_called()
    assert repository.data.installed is False


@pytest.mark.usefixtures("stored_repositories")
async def test_uninstall_repository_survives_a_failed_refresh(
    hass: HomeAssistant, hass_admin_user: MockUser, marketplace: MarketplaceManager
) -> None:
    """Test the uninstall goes on when GitHub cannot be asked."""
    repository = marketplace.repositories.get_by_id(REPOSITORY_PLUGIN_ID)

    with patch.object(
        repository, "update_repository", side_effect=MarketplaceError("Nope")
    ):
        await _async_call_tool(
            hass,
            hass_admin_user.id,
            UNINSTALL_REPOSITORY_TOOL,
            {"repository_id": REPOSITORY_PLUGIN_ID},
        )

    assert repository.data.installed is False


@pytest.mark.usefixtures("stored_repositories")
async def test_uninstall_repository_busy(
    hass: HomeAssistant, hass_admin_user: MockUser, marketplace: MarketplaceManager
) -> None:
    """Test a repository that is being installed is not refreshed or uninstalled."""
    repository = marketplace.repositories.get_by_id(REPOSITORY_PLUGIN_ID)

    with (
        patch.object(type(repository), "installing", PropertyMock(return_value=True)),
        patch.object(repository, "update_repository", AsyncMock()) as update,
        pytest.raises(HomeAssistantError, match="is being installed"),
    ):
        await _async_call_tool(
            hass,
            hass_admin_user.id,
            UNINSTALL_REPOSITORY_TOOL,
            {"repository_id": REPOSITORY_PLUGIN_ID},
        )

    update.assert_not_called()
    assert repository.data.installed is True


@pytest.mark.usefixtures("init_integration")
async def test_uninstall_repository_not_installed(
    hass: HomeAssistant, hass_admin_user: MockUser
) -> None:
    """Test a repository that is not installed."""
    with pytest.raises(HomeAssistantError, match="is not installed"):
        await _async_call_tool(
            hass,
            hass_admin_user.id,
            UNINSTALL_REPOSITORY_TOOL,
            {"repository_id": REPOSITORY_PLUGIN_ID},
        )


@pytest.mark.usefixtures("stored_repositories")
async def test_uninstall_repository_in_use(
    hass: HomeAssistant, hass_admin_user: MockUser, marketplace: MarketplaceManager
) -> None:
    """Test an integration that still has entries is not uninstalled."""
    repository = marketplace.repositories.get_by_id(REPOSITORY_INTEGRATION_ID)
    MockConfigEntry(domain=repository.data.domain).add_to_hass(hass)

    with pytest.raises(HomeAssistantError, match="is still set up"):
        await _async_call_tool(
            hass,
            hass_admin_user.id,
            UNINSTALL_REPOSITORY_TOOL,
            {"repository_id": REPOSITORY_INTEGRATION_ID},
        )

    assert repository.data.installed is True


@pytest.mark.parametrize(
    ("tool_name", "args"),
    [
        pytest.param(LIST_REPOSITORIES_TOOL, {"search": None}, id="search_type"),
        pytest.param(
            LIST_REPOSITORIES_TOOL, {"installed_only": "no"}, id="installed_only_type"
        ),
        pytest.param(GET_REPOSITORY_TOOL, {}, id="repository_without_id"),
        pytest.param(LIST_RELEASES_TOOL, {}, id="releases_without_id"),
        pytest.param(
            LIST_REMOVED_REPOSITORIES_TOOL, {"search": 1}, id="removed_search_type"
        ),
        pytest.param(INSTALL_REPOSITORY_TOOL, {}, id="install_without_id"),
        pytest.param(UNINSTALL_REPOSITORY_TOOL, {}, id="uninstall_without_id"),
    ],
)
@pytest.mark.usefixtures("init_integration")
async def test_invalid_arguments(
    hass: HomeAssistant, hass_admin_user: MockUser, tool_name: str, args: dict[str, Any]
) -> None:
    """Test arguments that do not fit the schema of the tool."""
    with pytest.raises(probatio.Invalid):
        await _async_call_tool(hass, hass_admin_user.id, tool_name, args)
