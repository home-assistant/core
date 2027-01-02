"""Tests for the zone LLM tools."""

import re
from typing import Any

import probatio
import pytest
from pytest_homeassistant.common import MockUser
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.zone import DOMAIN
from homeassistant.components.zone.const import DATA_ZONE
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er, llm
from homeassistant.setup import async_setup_component

WORK_ENTITY_ID = "zone.work"
WORK_ZONE = {
    "id": "work",
    "name": "Work",
    "latitude": 52.37,
    "longitude": 4.89,
    "radius": 200.0,
    "passive": False,
    "icon": "mdi:briefcase",
}
GYM_ZONE = {
    "id": "gym",
    "name": "Gym",
    "latitude": 52.35,
    "longitude": 4.87,
    "radius": 50.0,
    "passive": False,
}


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
    entity_registry: er.EntityRegistry,
) -> llm.APIInstance:
    """Set up a stored zone, a disabled stored zone and a YAML zone.

    Return the LLM API.
    """
    hass_storage[DOMAIN] = {
        "key": DOMAIN,
        "version": 1,
        "data": {"items": [WORK_ZONE, GYM_ZONE]},
    }
    entity_registry.async_get_or_create(
        DOMAIN,
        DOMAIN,
        GYM_ZONE["id"],
        suggested_object_id="gym",
        disabled_by=er.RegistryEntryDisabler.USER,
    )
    assert await async_setup_component(
        hass,
        DOMAIN,
        {
            DOMAIN: {
                "name": "School",
                "latitude": 52.36,
                "longitude": 4.88,
                "radius": 100,
                "passive": True,
            }
        },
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


async def test_list_zones(
    hass: HomeAssistant, llm_api: llm.APIInstance, snapshot: SnapshotAssertion
) -> None:
    """Test listing the zones with the persons in them."""
    hass.states.async_set("person.anna", "Work", {"in_zones": [WORK_ENTITY_ID]})
    await hass.async_block_till_done()

    assert await _call(llm_api, "zone__list_zones") == snapshot


async def test_list_zone_with_entity_name_and_icon(
    hass: HomeAssistant, entity_registry: er.EntityRegistry, llm_api: llm.APIInstance
) -> None:
    """Test a zone is listed with its stored name and icon."""
    entity_registry.async_update_entity(WORK_ENTITY_ID, name="Office", icon="mdi:desk")
    await hass.async_block_till_done()
    assert hass.states.get(WORK_ENTITY_ID).name == "Office"

    zones = (await _call(llm_api, "zone__list_zones"))["zones"]

    zone = next(zone for zone in zones if zone["entity_id"] == WORK_ENTITY_ID)
    assert zone["name"] == WORK_ZONE["name"]
    assert zone["icon"] == WORK_ZONE["icon"]


async def test_list_zone_enabled_again(
    hass: HomeAssistant, entity_registry: er.EntityRegistry, llm_api: llm.APIInstance
) -> None:
    """Test a zone that is enabled again but not loaded is listed from storage."""
    entity_registry.async_update_entity("zone.gym", disabled_by=None)
    await hass.async_block_till_done()
    # The entity registry writes a placeholder state without a location.
    assert hass.states.get("zone.gym").attributes["restored"] is True

    zones = (await _call(llm_api, "zone__list_zones"))["zones"]

    assert zones[0] == {
        "entity_id": "zone.gym",
        "name": "Gym",
        "latitude": 52.35,
        "longitude": 4.87,
        "radius": 50.0,
        "passive": False,
        "persons": [],
        "editable": True,
        "disabled": False,
    }


async def test_create_zone(hass: HomeAssistant, llm_api: llm.APIInstance) -> None:
    """Test creating a zone with the default settings."""
    assert await _call(
        llm_api, "zone__create_zone", name="Pool", latitude=52.35, longitude="4.87"
    ) == {
        "result": {
            "entity_id": "zone.pool",
            "name": "Pool",
            "latitude": 52.35,
            "longitude": 4.87,
            "radius": 100.0,
            "passive": False,
        }
    }
    assert hass.states.get("zone.pool").attributes["radius"] == 100.0


async def test_update_zone(hass: HomeAssistant, llm_api: llm.APIInstance) -> None:
    """Test that only the given settings of a zone change."""
    assert await _call(
        llm_api, "zone__update_zone", entity_id=WORK_ENTITY_ID, radius=500, passive=True
    ) == {
        "result": {
            "entity_id": WORK_ENTITY_ID,
            "name": "Work",
            "latitude": 52.37,
            "longitude": 4.89,
            "radius": 500.0,
            "passive": True,
            "icon": "mdi:briefcase",
        }
    }
    state = hass.states.get(WORK_ENTITY_ID)
    assert state.attributes["radius"] == 500.0
    assert state.attributes["passive"] is True


async def test_delete_zone(hass: HomeAssistant, llm_api: llm.APIInstance) -> None:
    """Test deleting a zone."""
    assert await _call(llm_api, "zone__delete_zone", entity_id=WORK_ENTITY_ID) == {
        "result": {"entity_id": WORK_ENTITY_ID}
    }
    await hass.async_block_till_done()
    assert hass.states.get(WORK_ENTITY_ID) is None
    assert WORK_ZONE["id"] not in hass.data[DATA_ZONE].storage_collection.data


async def test_update_renamed_zone(
    hass: HomeAssistant, entity_registry: er.EntityRegistry, llm_api: llm.APIInstance
) -> None:
    """Test that a zone is found by its new entity_id."""
    entity_registry.async_update_entity(WORK_ENTITY_ID, new_entity_id="zone.office")
    await hass.async_block_till_done()

    result = await _call(
        llm_api, "zone__update_zone", entity_id="zone.office", radius=300
    )

    assert result["result"]["entity_id"] == "zone.office"
    assert hass.states.get("zone.office").attributes["radius"] == 300.0


async def test_update_zone_without_settings(
    hass: HomeAssistant, llm_api: llm.APIInstance
) -> None:
    """Test that an update needs a setting to change."""
    with pytest.raises(
        HomeAssistantError, match="^Give at least one setting to change.$"
    ):
        await llm_api.async_call_tool(
            llm.ToolInput("zone__update_zone", {"entity_id": WORK_ENTITY_ID})
        )


@pytest.mark.parametrize(
    ("tool_name", "tool_args"),
    [
        pytest.param("zone__update_zone", {"radius": 1}, id="update"),
        pytest.param("zone__delete_zone", {}, id="delete"),
    ],
)
@pytest.mark.parametrize(
    ("entity_id", "error"),
    [
        pytest.param(
            "zone.home",
            "The home zone follows the location of the home. Use "
            "config__update_core_config to change it.",
            id="home",
        ),
        pytest.param(
            "zone.school",
            "Zone 'zone.school' comes from configuration.yaml and cannot be changed.",
            id="yaml",
        ),
        pytest.param("zone.unknown", "Zone 'zone.unknown' not found.", id="unknown"),
    ],
)
async def test_zone_not_editable(
    hass: HomeAssistant,
    llm_api: llm.APIInstance,
    tool_name: str,
    tool_args: dict[str, Any],
    entity_id: str,
    error: str,
) -> None:
    """Test that only zones made in the UI can be changed."""
    state = hass.states.get(entity_id)
    with pytest.raises(HomeAssistantError, match=f"^{re.escape(error)}$"):
        await llm_api.async_call_tool(
            llm.ToolInput(tool_name, {"entity_id": entity_id, **tool_args})
        )
    assert hass.states.get(entity_id) == state


async def test_yaml_home_zone_not_editable(
    hass: HomeAssistant, hass_admin_user: MockUser, llm_context: llm.LLMContext
) -> None:
    """Test a YAML zone named Home is reported as a YAML zone."""
    assert await async_setup_component(
        hass, DOMAIN, {DOMAIN: {"name": "Home", "latitude": 1, "longitude": 2}}
    )
    assert await async_setup_component(hass, "llm", {})
    llm_context.context = Context(user_id=hass_admin_user.id)
    llm_api = await llm.async_get_api(hass, llm.LLM_API_HOME_ASSISTANT, llm_context)

    with pytest.raises(
        HomeAssistantError,
        match="^Zone 'zone.home' comes from configuration.yaml and cannot be changed.$",
    ):
        await llm_api.async_call_tool(
            llm.ToolInput("zone__delete_zone", {"entity_id": "zone.home"})
        )
