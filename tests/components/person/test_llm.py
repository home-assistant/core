"""Tests for the person LLM tools."""

import re
from typing import Any

import probatio
import pytest
from pytest_homeassistant.common import MockUser
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.person import DOMAIN
from homeassistant.components.person.const import DATA_PERSON
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er, llm
from homeassistant.setup import async_setup_component

from .conftest import DEVICE_TRACKER, DEVICE_TRACKER_2

ANNA_ENTITY_ID = "person.anna"
USER_ID = "user-1"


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
    hass_storage: dict[str, Any],
    hass_admin_user: MockUser,
    llm_context: llm.LLMContext,
) -> llm.APIInstance:
    """Set up two stored persons and a YAML person, and return the LLM API."""
    MockUser(id=USER_ID).add_to_hass(hass)
    hass_storage[DOMAIN] = {
        "key": DOMAIN,
        "version": 2,
        "data": {
            "items": [
                {
                    "id": "anna",
                    "name": "Anna",
                    "user_id": hass_admin_user.id,
                    "device_trackers": [DEVICE_TRACKER],
                    "picture": "/local/anna.jpg",
                },
                {"id": "ben", "name": "ben", "user_id": None, "device_trackers": []},
            ]
        },
    }
    assert await async_setup_component(
        hass, DOMAIN, {DOMAIN: {"id": "carl", "name": "Carl"}}
    )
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


async def test_list_persons(
    hass: HomeAssistant, hass_admin_user: MockUser, llm_api: llm.APIInstance
) -> None:
    """Test listing the persons."""
    assert await _call(llm_api, "person__list_persons") == {
        "persons": [
            {
                "entity_id": ANNA_ENTITY_ID,
                "name": "Anna",
                "user_id": hass_admin_user.id,
                "device_trackers": [DEVICE_TRACKER],
                "editable": True,
                "state": "unknown",
            },
            {
                "entity_id": "person.ben",
                "name": "ben",
                "user_id": None,
                "device_trackers": [],
                "editable": True,
                "state": "unknown",
            },
            {
                "entity_id": "person.carl",
                "name": "Carl",
                "user_id": None,
                "device_trackers": [],
                "editable": False,
                "state": "unknown",
            },
        ]
    }


async def test_create_person(hass: HomeAssistant, llm_api: llm.APIInstance) -> None:
    """Test creating a person."""
    assert await _call(
        llm_api,
        "person__create_person",
        name="Dora",
        user_id=USER_ID,
        device_trackers=[DEVICE_TRACKER_2],
    ) == {
        "result": {
            "entity_id": "person.dora",
            "name": "Dora",
            "user_id": USER_ID,
            "device_trackers": [DEVICE_TRACKER_2],
            "editable": True,
            "state": "unknown",
        }
    }
    assert hass.states.get("person.dora").attributes["user_id"] == USER_ID


async def test_create_person_without_user(
    hass: HomeAssistant, llm_api: llm.APIInstance
) -> None:
    """Test a person without a user does not break the cleanup of removed users."""
    for name, user_id in (("Dora", ""), ("Eve", USER_ID)):
        await _call(llm_api, "person__create_person", name=name, user_id=user_id)
    persons = hass.data[DATA_PERSON].storage_collection.data
    assert persons["dora"]["user_id"] is None
    assert persons["eve"]["user_id"] == USER_ID

    await hass.auth.async_remove_user(await hass.auth.async_get_user(USER_ID))
    await hass.async_block_till_done()

    assert persons["eve"]["user_id"] is None


async def test_update_person_unlink_user(
    hass: HomeAssistant, llm_api: llm.APIInstance
) -> None:
    """Test an empty user ID removes the user from a person."""
    result = await _call(
        llm_api, "person__update_person", entity_id=ANNA_ENTITY_ID, user_id=""
    )

    assert result["result"]["user_id"] is None
    assert "user_id" not in hass.states.get(ANNA_ENTITY_ID).attributes


async def test_disabled_yaml_person_not_editable(
    hass: HomeAssistant, entity_registry: er.EntityRegistry, llm_api: llm.APIInstance
) -> None:
    """Test a disabled YAML person is reported as a YAML person."""
    entity_registry.async_update_entity(
        "person.carl", disabled_by=er.RegistryEntryDisabler.USER
    )
    await hass.async_block_till_done()
    assert hass.states.get("person.carl") is None

    with pytest.raises(
        HomeAssistantError,
        match="^Person 'person.carl' comes from configuration.yaml and cannot be "
        "changed.$",
    ):
        await llm_api.async_call_tool(
            llm.ToolInput("person__delete_person", {"entity_id": "person.carl"})
        )


@pytest.mark.parametrize(
    ("tool_args", "name", "device_trackers"),
    [
        pytest.param({"name": "Anne"}, "Anne", [DEVICE_TRACKER], id="name"),
        pytest.param(
            {"device_trackers": [DEVICE_TRACKER_2]},
            "Anna",
            [DEVICE_TRACKER_2],
            id="device_trackers",
        ),
        pytest.param({"device_trackers": []}, "Anna", [], id="no_device_trackers"),
    ],
)
async def test_update_person(
    hass: HomeAssistant,
    hass_admin_user: MockUser,
    llm_api: llm.APIInstance,
    tool_args: dict[str, Any],
    name: str,
    device_trackers: list[str],
) -> None:
    """Test that only the given settings of a person change."""
    assert await _call(
        llm_api, "person__update_person", entity_id=ANNA_ENTITY_ID, **tool_args
    ) == {
        "result": {
            "entity_id": ANNA_ENTITY_ID,
            "name": name,
            "user_id": hass_admin_user.id,
            "device_trackers": device_trackers,
            "editable": True,
            "state": "unknown",
        }
    }
    state = hass.states.get(ANNA_ENTITY_ID)
    assert state.name == name
    assert state.attributes["device_trackers"] == device_trackers
    assert state.attributes["entity_picture"] == "/local/anna.jpg"


async def test_update_renamed_person(
    hass: HomeAssistant, entity_registry: er.EntityRegistry, llm_api: llm.APIInstance
) -> None:
    """Test that a person is found by its new entity_id."""
    entity_registry.async_update_entity(ANNA_ENTITY_ID, new_entity_id="person.mom")
    await hass.async_block_till_done()

    result = await _call(
        llm_api, "person__update_person", entity_id="person.mom", name="Mom"
    )

    assert result["result"]["entity_id"] == "person.mom"
    assert hass.states.get("person.mom").name == "Mom"


async def test_delete_person(hass: HomeAssistant, llm_api: llm.APIInstance) -> None:
    """Test deleting a person."""
    assert await _call(llm_api, "person__delete_person", entity_id=ANNA_ENTITY_ID) == {
        "result": {"entity_id": ANNA_ENTITY_ID}
    }
    await hass.async_block_till_done()
    assert hass.states.get(ANNA_ENTITY_ID) is None
    assert "anna" not in hass.data[DATA_PERSON].storage_collection.data


async def test_update_person_without_settings(llm_api: llm.APIInstance) -> None:
    """Test that an update needs a setting to change."""
    with pytest.raises(
        HomeAssistantError, match="^Give at least one setting to change.$"
    ):
        await llm_api.async_call_tool(
            llm.ToolInput("person__update_person", {"entity_id": ANNA_ENTITY_ID})
        )


@pytest.mark.parametrize(
    ("tool_name", "tool_args", "user_id", "error"),
    [
        pytest.param(
            "person__create_person",
            {"name": "Dora"},
            "no-user",
            "Cannot create the person: User does not exist",
            id="create_unknown_user",
        ),
        pytest.param(
            "person__update_person",
            {"entity_id": "person.ben"},
            "no-user",
            "Cannot update the person: User does not exist",
            id="update_unknown_user",
        ),
    ],
)
async def test_invalid_user(
    hass: HomeAssistant,
    llm_api: llm.APIInstance,
    tool_name: str,
    tool_args: dict[str, Any],
    user_id: str,
    error: str,
) -> None:
    """Test that a person needs a user that exists."""
    persons = dict(hass.data[DATA_PERSON].storage_collection.data)
    with pytest.raises(HomeAssistantError, match=f"^{re.escape(error)}$"):
        await llm_api.async_call_tool(
            llm.ToolInput(tool_name, {**tool_args, "user_id": user_id})
        )
    assert hass.data[DATA_PERSON].storage_collection.data == persons


async def test_user_already_taken(
    hass_admin_user: MockUser, llm_api: llm.APIInstance
) -> None:
    """Test that a user can only belong to one person."""
    with pytest.raises(
        HomeAssistantError, match="^Cannot update the person: User already taken$"
    ):
        await llm_api.async_call_tool(
            llm.ToolInput(
                "person__update_person",
                {"entity_id": "person.ben", "user_id": hass_admin_user.id},
            )
        )


@pytest.mark.parametrize(
    ("tool_name", "tool_args"),
    [
        pytest.param("person__update_person", {"name": "New"}, id="update"),
        pytest.param("person__delete_person", {}, id="delete"),
    ],
)
@pytest.mark.parametrize(
    ("entity_id", "error"),
    [
        pytest.param(
            "person.carl",
            "Person 'person.carl' comes from configuration.yaml and cannot be changed.",
            id="yaml",
        ),
        pytest.param(
            "person.unknown", "Person 'person.unknown' not found.", id="unknown"
        ),
    ],
)
async def test_person_not_editable(
    hass: HomeAssistant,
    llm_api: llm.APIInstance,
    tool_name: str,
    tool_args: dict[str, Any],
    entity_id: str,
    error: str,
) -> None:
    """Test that only persons made in the UI can be changed."""
    state = hass.states.get(entity_id)
    with pytest.raises(HomeAssistantError, match=f"^{re.escape(error)}$"):
        await llm_api.async_call_tool(
            llm.ToolInput(tool_name, {"entity_id": entity_id, **tool_args})
        )
    assert hass.states.get(entity_id) == state


@pytest.mark.parametrize(
    ("tool_name", "tool_args"),
    [
        pytest.param("person__create_person", {}, id="create_no_name"),
        pytest.param("person__create_person", {"name": " "}, id="create_empty_name"),
        pytest.param(
            "person__create_person",
            {"name": "Dora", "device_trackers": ["sensor.phone"]},
            id="create_no_device_tracker",
        ),
        pytest.param(
            "person__update_person",
            {"entity_id": "zone.home", "name": "New"},
            id="update_no_person",
        ),
        pytest.param("person__delete_person", {}, id="delete_no_entity"),
    ],
)
async def test_invalid_args(
    llm_api: llm.APIInstance, tool_name: str, tool_args: dict[str, Any]
) -> None:
    """Test invalid arguments are rejected by the tool schemas."""
    with pytest.raises(probatio.Invalid):
        await llm_api.async_call_tool(llm.ToolInput(tool_name, tool_args))
