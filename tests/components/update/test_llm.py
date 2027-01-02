"""Tests for the update LLM tools."""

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
)
from homeassistant.const import CONF_PLATFORM
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import llm
from homeassistant.setup import async_setup_component

from .common import MockUpdateEntity

GET_UPDATES_TOOL = "update__get_updates"
GET_RELEASE_NOTES_TOOL = "update__get_release_notes"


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
) -> llm.APIInstance:
    """Set up the update entities and return the Home Assistant LLM API."""
    setup_test_component_platform(
        hass,
        DOMAIN,
        [
            *mock_update_entities,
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
    hass: HomeAssistant,
    llm_api: llm.APIInstance,
    snapshot: SnapshotAssertion,
    tool_args: dict[str, Any],
) -> None:
    """Test the updates are returned."""
    await hass.services.async_call(
        DOMAIN, "skip", {"entity_id": "update.update_backup"}, blocking=True
    )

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
    await hass.services.async_call(
        DOMAIN, "install", {"entity_id": entity_id}, blocking=True
    )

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


async def test_get_release_notes_missing(llm_api: llm.APIInstance) -> None:
    """Test an update without release notes returns none."""
    entity_id = "update.update_with_release_notes"
    with patch.object(MockUpdateEntity, "release_notes", return_value=None):
        result = await _call(llm_api, GET_RELEASE_NOTES_TOOL, entity_id=entity_id)

    assert result == {
        "entity_id": entity_id,
        "release_notes": None,
        "messages": [],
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
    ],
)
async def test_invalid_args(
    llm_api: llm.APIInstance, tool_name: str, tool_args: dict[str, Any]
) -> None:
    """Test invalid arguments are rejected by the tool schemas."""
    with pytest.raises(probatio.Invalid):
        await llm_api.async_call_tool(llm.ToolInput(tool_name, tool_args))
