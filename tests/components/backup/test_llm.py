"""Test the backup LLM tools."""

from dataclasses import replace
from typing import Any
from unittest.mock import ANY, AsyncMock, Mock, patch

from freezegun.api import FrozenDateTimeFactory
import probatio
import pytest
from pytest_homeassistant.common import MockUser
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.backup import (
    DOMAIN,
    AddonInfo,
    BackupAgentError,
    Folder,
    ManagerBackup,
    store,
)
from homeassistant.components.backup.const import DATA_MANAGER
from homeassistant.components.backup.manager import AgentBackupStatus
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import llm
from homeassistant.setup import async_setup_component

from .common import (
    LOCAL_AGENT_ID,
    TEST_BACKUP_ABC123,
    TEST_BACKUP_DEF456,
    setup_backup_integration,
)

GET_BACKUPS_TOOL = "backup__get_backups"
GET_CONFIG_TOOL = "backup__get_config"
CREATE_BACKUP_TOOL = "backup__create_backup"
REMOTE_AGENT_ID = "test.remote"
FAILED_BACKUP = ManagerBackup(
    addons=[AddonInfo(name="Test", slug="test", version="1.0.0")],
    agents={LOCAL_AGENT_ID: AgentBackupStatus(protected=True, size=1024)},
    backup_id="failed",
    database_included=True,
    date="2024-11-13T04:45:00.000Z",
    extra_metadata={},
    failed_addons=[AddonInfo(name="Broken", slug="broken", version="2.0.0")],
    failed_agent_ids=[REMOTE_AGENT_ID],
    failed_folders=[Folder.MEDIA],
    folders=[Folder.SHARE],
    homeassistant_included=True,
    homeassistant_version="2024.11.0",
    name="Failed",
    with_automatic_settings=False,
)


@pytest.fixture
def llm_context() -> llm.LLMContext:
    """Return an LLM context."""
    return llm.LLMContext(
        platform="test",
        context=None,
        language="*",
        assistant="conversation",
        device_id=None,
    )


async def _async_get_api(
    hass: HomeAssistant, hass_admin_user: MockUser, llm_context: llm.LLMContext
) -> llm.APIInstance:
    """Set up the llm component and return the Home Assistant LLM API."""
    assert await async_setup_component(hass, "llm", {})
    llm_context.context = Context(user_id=hass_admin_user.id)
    return await llm.async_get_api(hass, llm.LLM_API_HOME_ASSISTANT, llm_context)


async def _call(
    llm_api: llm.APIInstance, tool_name: str, **tool_args: Any
) -> dict[str, Any]:
    """Call a tool and return its data."""
    result = await llm_api.async_call_tool(llm.ToolInput(tool_name, tool_args))
    assert not result.error
    return result.data


async def test_tool_exposure_and_schema(
    hass: HomeAssistant,
    hass_admin_user: MockUser,
    llm_context: llm.LLMContext,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the tools are only exposed on the Home Assistant API."""
    await setup_backup_integration(hass)
    llm_api = await _async_get_api(hass, hass_admin_user, llm_context)
    assist_api = await llm.async_get_api(hass, llm.LLM_API_ASSIST, llm_context)
    assert all(tool.integration != DOMAIN for tool in assist_api.tools)

    tools = [tool for tool in llm_api.tools if tool.integration == DOMAIN]
    assert {
        tool.name: {
            "title": tool.title,
            "description": tool.description,
            "annotations": tool.annotations,
            "parameters": probatio.to_openapi(
                tool.parameters,
                custom_serializer=llm_api.custom_serializer,
                openapi_version="3.1.0",
            ),
        }
        for tool in tools
    } == snapshot


@pytest.mark.parametrize(
    "tool_args",
    [
        pytest.param({}, id="all"),
        pytest.param({"limit": 1}, id="limit"),
    ],
)
async def test_get_backups(
    hass: HomeAssistant,
    hass_admin_user: MockUser,
    llm_context: llm.LLMContext,
    tool_args: dict[str, Any],
    snapshot: SnapshotAssertion,
) -> None:
    """Test the backups are listed newest first with their locations."""
    await setup_backup_integration(
        hass,
        backups={
            LOCAL_AGENT_ID: [TEST_BACKUP_ABC123],
            REMOTE_AGENT_ID: [TEST_BACKUP_ABC123, TEST_BACKUP_DEF456],
        },
        remote_agents=[REMOTE_AGENT_ID],
    )
    llm_api = await _async_get_api(hass, hass_admin_user, llm_context)

    assert await _call(llm_api, GET_BACKUPS_TOOL, **tool_args) == snapshot


async def test_get_backups_with_failures(
    hass: HomeAssistant,
    hass_admin_user: MockUser,
    llm_context: llm.LLMContext,
    snapshot: SnapshotAssertion,
) -> None:
    """Test what a backup could not store and unreadable locations are listed."""
    await setup_backup_integration(hass)
    llm_api = await _async_get_api(hass, hass_admin_user, llm_context)

    with patch(
        "homeassistant.components.backup.BackupManager.async_get_backups",
        return_value=(
            {FAILED_BACKUP.backup_id: FAILED_BACKUP},
            {REMOTE_AGENT_ID: BackupAgentError("Boom!")},
        ),
    ):
        assert await _call(llm_api, GET_BACKUPS_TOOL) == snapshot


@patch("homeassistant.components.backup.config.random.randint", Mock(return_value=600))
async def test_get_config(
    hass: HomeAssistant,
    hass_admin_user: MockUser,
    llm_context: llm.LLMContext,
    hass_storage: dict[str, Any],
    freezer: FrozenDateTimeFactory,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the settings and the state of automatic backups are returned."""
    await hass.config.async_set_time_zone("Europe/Amsterdam")
    freezer.move_to("2024-11-13T12:01:00+01:00")
    hass_storage[DOMAIN] = {
        "data": {
            "backups": [],
            "config": {
                "agents": {
                    LOCAL_AGENT_ID: {
                        "protected": True,
                        "retention": {"copies": 5, "days": None},
                    },
                    REMOTE_AGENT_ID: {"protected": False, "retention": None},
                },
                "automatic_backups_configured": True,
                "create_backup": {
                    "agent_ids": [LOCAL_AGENT_ID, REMOTE_AGENT_ID],
                    "include_addons": None,
                    "include_all_addons": False,
                    "include_database": True,
                    "include_folders": None,
                    "name": "Automatic",
                    "password": "hunter2",
                },
                "retention": {"copies": None, "days": 7},
                "last_attempted_automatic_backup": "2024-11-13T04:45:00+01:00",
                "last_completed_automatic_backup": "2024-11-12T04:45:00+01:00",
                "last_completed_automatic_backup_size": 1024,
                "last_attempted_manual_backup": "2024-11-14T02:00:00+01:00",
                "last_completed_manual_backup": "2024-11-13T02:00:00+01:00",
                "last_completed_manual_backup_size": 2048,
                "schedule": {
                    "days": ["mon", "thu"],
                    "recurrence": "custom_days",
                    "time": "04:45",
                },
            },
        },
        "key": DOMAIN,
        "version": store.STORAGE_VERSION,
        "minor_version": store.STORAGE_VERSION_MINOR,
    }
    await setup_backup_integration(hass, remote_agents=[REMOTE_AGENT_ID])
    llm_api = await _async_get_api(hass, hass_admin_user, llm_context)

    result = await _call(llm_api, GET_CONFIG_TOOL)

    assert "hunter2" not in str(result)
    assert result == snapshot


async def test_get_config_defaults(
    hass: HomeAssistant,
    hass_admin_user: MockUser,
    llm_context: llm.LLMContext,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the settings before automatic backups are configured."""
    await setup_backup_integration(hass)
    llm_api = await _async_get_api(hass, hass_admin_user, llm_context)

    assert await _call(llm_api, GET_CONFIG_TOOL) == snapshot


async def test_get_backups_agent_error(
    hass: HomeAssistant,
    hass_admin_user: MockUser,
    llm_context: llm.LLMContext,
) -> None:
    """Test a location that fails to list its backups is reported."""
    remote_agents = await setup_backup_integration(
        hass, remote_agents=[REMOTE_AGENT_ID]
    )
    remote_agents[REMOTE_AGENT_ID].async_list_backups = AsyncMock(
        side_effect=BackupAgentError("Boom!")
    )
    llm_api = await _async_get_api(hass, hass_admin_user, llm_context)

    result = await _call(llm_api, GET_BACKUPS_TOOL)

    assert result["location_errors"] == {REMOTE_AGENT_ID: "Boom!"}


def _storage(agent_ids: list[str]) -> dict[str, Any]:
    """Return stored backup settings for automatic backups to the given agents.

    The frontend setup of automatic backups is not done.
    """
    return {
        "data": {
            "backups": [],
            "config": {
                "agents": {},
                "automatic_backups_configured": False,
                "create_backup": {
                    "agent_ids": agent_ids,
                    "include_addons": None,
                    "include_all_addons": False,
                    "include_database": True,
                    "include_folders": None,
                    "name": "Automatic",
                    "password": "hunter2",
                },
                "retention": {"copies": None, "days": None},
                "last_attempted_automatic_backup": None,
                "last_completed_automatic_backup": None,
                "last_completed_automatic_backup_size": None,
                "last_attempted_manual_backup": None,
                "last_completed_manual_backup": None,
                "last_completed_manual_backup_size": None,
                "schedule": {"days": [], "recurrence": "never", "time": None},
            },
        },
        "key": DOMAIN,
        "version": store.STORAGE_VERSION,
        "minor_version": store.STORAGE_VERSION_MINOR,
    }


async def test_create_backup(
    hass: HomeAssistant,
    hass_admin_user: MockUser,
    llm_context: llm.LLMContext,
    hass_storage: dict[str, Any],
    create_backup: AsyncMock,
) -> None:
    """Test a backup is started with the automatic backup settings."""
    # The settings have a password, so the new backup is encrypted
    create_backup.return_value[1].result().backup.protected = True
    hass_storage[DOMAIN] = _storage([REMOTE_AGENT_ID])
    await setup_backup_integration(hass, remote_agents=[REMOTE_AGENT_ID])
    llm_api = await _async_get_api(hass, hass_admin_user, llm_context)

    assert await _call(llm_api, CREATE_BACKUP_TOOL) == {"backup_job_id": "abc123"}

    create_backup.assert_called_once_with(
        agent_ids=[REMOTE_AGENT_ID],
        backup_name="Automatic",
        extra_metadata={"instance_id": "our_uuid", "with_automatic_settings": True},
        include_addons=None,
        include_all_addons=False,
        include_database=True,
        include_folders=None,
        include_homeassistant=True,
        on_progress=ANY,
        password="hunter2",
    )
    await hass.async_block_till_done()
    assert hass.data[DATA_MANAGER].config.data.last_completed_automatic_backup


async def test_create_backup_not_configured(
    hass: HomeAssistant,
    hass_admin_user: MockUser,
    llm_context: llm.LLMContext,
    hass_storage: dict[str, Any],
    create_backup: AsyncMock,
) -> None:
    """Test no backup is started without a location for automatic backups."""
    hass_storage[DOMAIN] = _storage([])
    await setup_backup_integration(hass, remote_agents=[REMOTE_AGENT_ID])
    llm_api = await _async_get_api(hass, hass_admin_user, llm_context)

    with pytest.raises(
        HomeAssistantError, match="No location is selected for automatic backups"
    ):
        await _call(llm_api, CREATE_BACKUP_TOOL)

    create_backup.assert_not_called()


async def test_get_backups_newest_first(
    hass: HomeAssistant,
    hass_admin_user: MockUser,
    llm_context: llm.LLMContext,
) -> None:
    """Test backups are sorted on their time, not on the text of their date."""
    older = replace(FAILED_BACKUP, backup_id="older", date="2024-10-27T02:45:00+02:00")
    newer = replace(FAILED_BACKUP, backup_id="newer", date="2024-10-27T02:15:00+01:00")
    await setup_backup_integration(hass)
    llm_api = await _async_get_api(hass, hass_admin_user, llm_context)

    with patch(
        "homeassistant.components.backup.BackupManager.async_get_backups",
        return_value=({"older": older, "newer": newer}, {}),
    ):
        result = await _call(llm_api, GET_BACKUPS_TOOL, limit=1)

    assert [backup["backup_id"] for backup in result["backups"]] == ["newer"]


@pytest.mark.parametrize(
    ("password", "agent_config", "protected"),
    [
        pytest.param("hunter2", None, True, id="password"),
        pytest.param(None, None, False, id="no_password"),
        pytest.param(
            "hunter2", {"protected": False, "retention": None}, False, id="unprotected"
        ),
        pytest.param(
            None,
            {"protected": True, "retention": None},
            False,
            id="protected_without_password",
        ),
    ],
)
async def test_get_config_protected(
    hass: HomeAssistant,
    hass_admin_user: MockUser,
    llm_context: llm.LLMContext,
    hass_storage: dict[str, Any],
    password: str | None,
    agent_config: dict[str, Any] | None,
    protected: bool,
) -> None:
    """Test a location is only reported as encrypted when backups get a password."""
    hass_storage[DOMAIN] = {
        "data": {
            "backups": [],
            "config": {
                "agents": {LOCAL_AGENT_ID: agent_config} if agent_config else {},
                "automatic_backups_configured": True,
                "create_backup": {
                    "agent_ids": [LOCAL_AGENT_ID],
                    "include_addons": None,
                    "include_all_addons": False,
                    "include_database": True,
                    "include_folders": None,
                    "name": None,
                    "password": password,
                },
                "retention": {"copies": None, "days": None},
                "last_attempted_automatic_backup": None,
                "last_completed_automatic_backup": None,
                "last_completed_automatic_backup_size": None,
                "last_attempted_manual_backup": None,
                "last_completed_manual_backup": None,
                "last_completed_manual_backup_size": None,
                "schedule": {"days": [], "recurrence": "never", "time": None},
            },
        },
        "key": DOMAIN,
        "version": store.STORAGE_VERSION,
        "minor_version": store.STORAGE_VERSION_MINOR,
    }
    await setup_backup_integration(hass)
    llm_api = await _async_get_api(hass, hass_admin_user, llm_context)

    result = await _call(llm_api, GET_CONFIG_TOOL)

    assert result["locations"][LOCAL_AGENT_ID]["protected"] is protected
