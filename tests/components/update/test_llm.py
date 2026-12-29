"""Tests for the update LLM tools."""

import asyncio
from typing import Any
from unittest.mock import patch

import probatio
import pytest
from pytest_homeassistant.common import MockUser, setup_test_component_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.update import (
    DOMAIN,
    RELEASE_NOTES_MESSAGE_DO_NOT_INTERRUPT,
    UpdateEntityFeature,
    UpdateEntityStateAttribute,
)
from homeassistant.const import CONF_PLATFORM, STATE_OFF, STATE_ON
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import llm
from homeassistant.setup import async_setup_component

from .common import MockUpdateEntity

GET_UPDATES_TOOL = "update__get_updates"
GET_RELEASE_NOTES_TOOL = "update__get_release_notes"
INSTALL_TOOL = "update__install"
SKIP_TOOL = "update__skip"


class SlowUpdateEntity(MockUpdateEntity):
    """Update entity with an install that waits for the test."""

    def __init__(self, **values: Any) -> None:
        """Initialize the entity."""
        super().__init__(**values)
        self.finish_install = asyncio.Event()
        self.install_error: HomeAssistantError | None = None

    async def async_install(
        self, version: str | None, backup: bool, **kwargs: Any
    ) -> None:
        """Install the update when the test allows it."""
        await self.finish_install.wait()
        if self.install_error:
            raise self.install_error
        self._attr_installed_version = self.latest_version


class CommandUpdateEntity(MockUpdateEntity):
    """Update entity with an install that only sends a command."""

    async def async_install(
        self, version: str | None, backup: bool, **kwargs: Any
    ) -> None:
        """Send the install command."""


class RefreshUpdateEntity(MockUpdateEntity):
    """Update entity that finds a newer version during the install."""

    async def async_install(
        self, version: str | None, backup: bool, **kwargs: Any
    ) -> None:
        """Install the latest version and find a newer one."""
        self._attr_installed_version = self.latest_version
        self._attr_latest_version = "1.0.2"


@pytest.fixture
def slow_update() -> SlowUpdateEntity:
    """Return an update entity with a slow install."""
    return SlowUpdateEntity(
        name="Slow update",
        unique_id="slow_update",
        installed_version="1.0.0",
        latest_version="1.0.1",
        supported_features=UpdateEntityFeature.INSTALL,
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


@pytest.fixture
async def llm_api(
    hass: HomeAssistant,
    hass_admin_user: MockUser,
    llm_context: llm.LLMContext,
    mock_update_entities: list[MockUpdateEntity],
    slow_update: SlowUpdateEntity,
) -> llm.APIInstance:
    """Set up the update entities and return the Home Assistant LLM API."""
    setup_test_component_platform(
        hass,
        DOMAIN,
        [
            *mock_update_entities,
            slow_update,
            CommandUpdateEntity(
                name="Command update",
                unique_id="command_update",
                installed_version="1.0.0",
                latest_version="1.0.1",
                supported_features=UpdateEntityFeature.INSTALL,
            ),
            RefreshUpdateEntity(
                name="Refresh update",
                unique_id="refresh_update",
                installed_version="1.0.0",
                latest_version="1.0.1",
                supported_features=UpdateEntityFeature.INSTALL,
            ),
            MockUpdateEntity(
                name="Update with messages",
                unique_id="with_messages",
                installed_version="1.0.0",
                latest_version="1.0.1",
                release_summary="Fixes bugs",
                release_url="https://example.com/release",
                title="Firmware",
                release_notes_messages=(RELEASE_NOTES_MESSAGE_DO_NOT_INTERRUPT,),
                supported_features=UpdateEntityFeature.INSTALL
                | UpdateEntityFeature.RELEASE_NOTES,
            ),
            MockUpdateEntity(
                name="Update unavailable",
                unique_id="unavailable",
                available=False,
                installed_version="1.0.0",
                latest_version="1.0.1",
                supported_features=UpdateEntityFeature.INSTALL
                | UpdateEntityFeature.RELEASE_NOTES,
            ),
        ],
    )
    assert await async_setup_component(hass, DOMAIN, {DOMAIN: {CONF_PLATFORM: "test"}})
    assert await async_setup_component(hass, "llm", {})
    await hass.async_block_till_done()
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
    llm_api: llm.APIInstance,
    llm_context: llm.LLMContext,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the tools are only exposed on the Home Assistant API."""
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
        pytest.param({}, id="pending"),
        pytest.param({"include_up_to_date": True}, id="all"),
    ],
)
async def test_get_updates(
    llm_api: llm.APIInstance, snapshot: SnapshotAssertion, tool_args: dict[str, Any]
) -> None:
    """Test the updates are returned."""
    await _call(llm_api, SKIP_TOOL, entity_id="update.update_backup", skip=True)

    assert await _call(llm_api, GET_UPDATES_TOOL, **tool_args) == snapshot


@pytest.mark.parametrize(
    ("entity_id", "expected"),
    [
        pytest.param(
            "update.update_with_release_notes",
            {"release_notes": "Release notes", "messages": []},
            id="no_messages",
        ),
        pytest.param(
            "update.update_with_messages",
            {
                "release_notes": "Release notes",
                "messages": [
                    {
                        "severity": "warning",
                        "message": (
                            "Do not restart, remove power from, or otherwise "
                            "interrupt the device while the update is in progress."
                        ),
                    }
                ],
            },
            id="messages",
        ),
    ],
)
async def test_get_release_notes(
    llm_api: llm.APIInstance, entity_id: str, expected: dict[str, Any]
) -> None:
    """Test the release notes and their messages are returned."""
    result = await _call(llm_api, GET_RELEASE_NOTES_TOOL, entity_id=entity_id)

    assert result == {"entity_id": entity_id, **expected}


async def test_get_release_notes_messages_of_installed_update(
    hass: HomeAssistant, llm_api: llm.APIInstance
) -> None:
    """Test an installed update has no messages about the install."""
    entity_id = "update.update_with_messages"
    await _call(llm_api, INSTALL_TOOL, entity_id=entity_id)

    result = await _call(llm_api, GET_RELEASE_NOTES_TOOL, entity_id=entity_id)

    assert result["messages"] == []


async def test_get_release_notes_language(
    hass: HomeAssistant, llm_api: llm.APIInstance, llm_context: llm.LLMContext
) -> None:
    """Test the messages use the language of the LLM context."""
    llm_context.language = "de"
    with patch(
        "homeassistant.components.update.async_get_translations", return_value={}
    ) as mock_get_translations:
        await _call(
            llm_api, GET_RELEASE_NOTES_TOOL, entity_id="update.update_with_messages"
        )

    assert mock_get_translations.call_args_list[0].args[1] == "de"


async def test_get_release_notes_truncated(llm_api: llm.APIInstance) -> None:
    """Test long release notes are truncated."""
    entity_id = "update.update_with_release_notes"
    with patch("homeassistant.components.update.llm._MAX_RELEASE_NOTES", 7):
        result = await _call(llm_api, GET_RELEASE_NOTES_TOOL, entity_id=entity_id)

    assert result == {
        "entity_id": entity_id,
        "release_notes": "Release",
        "messages": [],
        "truncated": True,
    }


@pytest.mark.parametrize(
    ("tool_name", "tool_args", "error"),
    [
        pytest.param(
            GET_RELEASE_NOTES_TOOL,
            {"entity_id": "update.unknown"},
            "Update 'update.unknown' not found.",
            id="release_notes_not_found",
        ),
        pytest.param(
            GET_RELEASE_NOTES_TOOL,
            {"entity_id": "update.update_unavailable"},
            "Update 'update.update_unavailable' is not available.",
            id="release_notes_unavailable",
        ),
        pytest.param(
            GET_RELEASE_NOTES_TOOL,
            {"entity_id": "update.update_available"},
            "Update 'update.update_available' does not have release notes.",
            id="release_notes_not_supported",
        ),
        pytest.param(
            INSTALL_TOOL,
            {"entity_id": "update.unknown"},
            "Update 'update.unknown' not found.",
            id="install_not_found",
        ),
        pytest.param(
            INSTALL_TOOL,
            {"entity_id": "update.update_unavailable"},
            "Update 'update.update_unavailable' is not available.",
            id="install_unavailable",
        ),
        pytest.param(
            SKIP_TOOL,
            {"entity_id": "update.unknown", "skip": True},
            "Update 'update.unknown' not found.",
            id="skip_not_found",
        ),
        pytest.param(
            SKIP_TOOL,
            {"entity_id": "update.update_unavailable", "skip": False},
            "Update 'update.update_unavailable' is not available.",
            id="skip_unavailable",
        ),
    ],
)
async def test_entity_errors(
    llm_api: llm.APIInstance, tool_name: str, tool_args: dict[str, Any], error: str
) -> None:
    """Test an error is raised for an update that cannot be used."""
    with pytest.raises(HomeAssistantError) as exc_info:
        await llm_api.async_call_tool(llm.ToolInput(tool_name, tool_args))

    assert str(exc_info.value) == error


@pytest.mark.parametrize(
    ("tool_args", "installed_version"),
    [
        pytest.param({"entity_id": "update.update_available"}, "1.0.1", id="latest"),
        pytest.param(
            {"entity_id": "update.update_backup", "version": "0.9.9", "backup": True},
            "0.9.9",
            id="version_and_backup",
        ),
    ],
)
async def test_install(
    hass: HomeAssistant,
    llm_api: llm.APIInstance,
    tool_args: dict[str, Any],
    installed_version: str,
) -> None:
    """Test an update is installed."""
    result = await _call(llm_api, INSTALL_TOOL, **tool_args)

    assert result == {
        "entity_id": tool_args["entity_id"],
        "status": "finished",
        "installed_version": installed_version,
    }
    state = hass.states.get(tool_args["entity_id"])
    assert (
        state.attributes[UpdateEntityStateAttribute.INSTALLED_VERSION]
        == installed_version
    )


@pytest.mark.parametrize(
    ("tool_args", "translation_key"),
    [
        pytest.param(
            {"entity_id": "update.no_update"},
            "no_update_available",
            id="no_update",
        ),
        pytest.param(
            {"entity_id": "update.update_available", "version": "0.9.9"},
            "specific_version_not_supported",
            id="specific_version_not_supported",
        ),
        pytest.param(
            {"entity_id": "update.update_available", "backup": True},
            "backup_not_supported",
            id="backup_not_supported",
        ),
        pytest.param(
            {"entity_id": "update.update_already_in_progress"},
            "update_in_progress",
            id="in_progress",
        ),
        pytest.param(
            {"entity_id": "update.update_no_install"},
            "service_not_supported",
            id="install_not_supported",
        ),
    ],
)
async def test_install_errors(
    llm_api: llm.APIInstance, tool_args: dict[str, Any], translation_key: str
) -> None:
    """Test the errors of the install action are raised."""
    with pytest.raises(HomeAssistantError) as exc_info:
        await llm_api.async_call_tool(llm.ToolInput(INSTALL_TOOL, tool_args))

    assert exc_info.value.translation_key == translation_key


async def test_install_newer_version_found(llm_api: llm.APIInstance) -> None:
    """Test an install is finished when a newer version shows during it."""
    entity_id = "update.refresh_update"

    result = await _call(llm_api, INSTALL_TOOL, entity_id=entity_id)

    assert result == {
        "entity_id": entity_id,
        "status": "finished",
        "installed_version": "1.0.1",
    }


async def test_install_command_only(
    hass: HomeAssistant, llm_api: llm.APIInstance
) -> None:
    """Test an install that only sends a command is not reported as finished."""
    entity_id = "update.command_update"

    result = await _call(llm_api, INSTALL_TOOL, entity_id=entity_id)

    assert result == {"entity_id": entity_id, "status": "in_progress"}
    state = hass.states.get(entity_id)
    assert state.attributes[UpdateEntityStateAttribute.INSTALLED_VERSION] == "1.0.0"


@pytest.mark.parametrize(
    ("install_error", "installed_version", "log"),
    [
        pytest.param(None, "1.0.1", "", id="installed"),
        pytest.param(
            HomeAssistantError("Device lost"),
            "1.0.0",
            "Error installing update.slow_update: Device lost",
            id="failed",
        ),
    ],
)
async def test_install_in_progress(
    hass: HomeAssistant,
    llm_api: llm.APIInstance,
    slow_update: SlowUpdateEntity,
    caplog: pytest.LogCaptureFixture,
    install_error: HomeAssistantError | None,
    installed_version: str,
    log: str,
) -> None:
    """Test a long install continues after the tool returned."""
    entity_id = "update.slow_update"
    slow_update.install_error = install_error
    with patch("homeassistant.components.update.llm._INSTALL_WAIT", 0):
        result = await _call(llm_api, INSTALL_TOOL, entity_id=entity_id)

    assert result == {"entity_id": entity_id, "status": "in_progress"}
    state = hass.states.get(entity_id)
    assert state.attributes[UpdateEntityStateAttribute.IN_PROGRESS] is True

    slow_update.finish_install.set()
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state.attributes[UpdateEntityStateAttribute.IN_PROGRESS] is False
    assert (
        state.attributes[UpdateEntityStateAttribute.INSTALLED_VERSION]
        == installed_version
    )
    assert log in caplog.text


async def test_skip(hass: HomeAssistant, llm_api: llm.APIInstance) -> None:
    """Test an update is skipped, and no longer skipped."""
    entity_id = "update.update_available"

    result = await _call(llm_api, SKIP_TOOL, entity_id=entity_id, skip=True)

    assert result == {"entity_id": entity_id, "skipped": True}
    state = hass.states.get(entity_id)
    assert state.state == STATE_OFF
    assert state.attributes[UpdateEntityStateAttribute.SKIPPED_VERSION] == "1.0.1"

    result = await _call(llm_api, SKIP_TOOL, entity_id=entity_id, skip=False)

    assert result == {"entity_id": entity_id, "skipped": False}
    state = hass.states.get(entity_id)
    assert state.state == STATE_ON
    assert state.attributes[UpdateEntityStateAttribute.SKIPPED_VERSION] is None


@pytest.mark.parametrize(
    ("skip", "translation_key"),
    [
        pytest.param(True, "skip_not_supported", id="skip"),
        pytest.param(False, "clear_skipped_not_supported", id="stop_skipping"),
    ],
)
async def test_skip_auto_update(
    llm_api: llm.APIInstance, skip: bool, translation_key: str
) -> None:
    """Test an update that is installed automatically cannot be skipped."""
    with pytest.raises(HomeAssistantError) as exc_info:
        await llm_api.async_call_tool(
            llm.ToolInput(
                SKIP_TOOL,
                {"entity_id": "update.update_with_auto_update", "skip": skip},
            )
        )

    assert exc_info.value.translation_key == translation_key


@pytest.mark.parametrize(
    ("tool_name", "tool_args"),
    [
        pytest.param(
            GET_UPDATES_TOOL, {"include_up_to_date": "yes"}, id="get_invalid_bool"
        ),
        pytest.param(GET_RELEASE_NOTES_TOOL, {}, id="release_notes_no_entity"),
        pytest.param(
            GET_RELEASE_NOTES_TOOL,
            {"entity_id": "update"},
            id="release_notes_invalid_entity_id",
        ),
        pytest.param(
            INSTALL_TOOL,
            {"entity_id": "update.update_available", "version": " "},
            id="install_empty_version",
        ),
        pytest.param(
            INSTALL_TOOL,
            {"entity_id": "update.update_available", "backup": "yes"},
            id="install_invalid_backup",
        ),
        pytest.param(
            SKIP_TOOL, {"entity_id": "update.update_available"}, id="skip_no_skip"
        ),
    ],
)
async def test_invalid_args(
    llm_api: llm.APIInstance, tool_name: str, tool_args: dict[str, Any]
) -> None:
    """Test invalid arguments are rejected by the tool schemas."""
    with pytest.raises(probatio.Invalid):
        await llm_api.async_call_tool(llm.ToolInput(tool_name, tool_args))
