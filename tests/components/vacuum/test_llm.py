"""Tests for the vacuum LLM tools platform."""

from dataclasses import asdict
from typing import Any
from unittest.mock import patch

import probatio
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    MockModule,
    mock_integration,
    setup_test_component_platform,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components import llm as llm_component
from homeassistant.components.homeassistant.exposed_entities import async_expose_entity
from homeassistant.components.vacuum import DOMAIN, Segment, llm as vacuum_llm
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import area_registry as ar, entity_registry as er, llm
from homeassistant.setup import async_setup_component

from . import (
    SEGMENTS,
    MockVacuum,
    MockVacuumWithCleanArea,
    help_async_setup_entry_init,
    help_async_unload_entry,
)

ENTITY_ID = "vacuum.test"
GET_SEGMENTS_TOOL = "vacuum__get_segments"
SET_AREA_MAPPING_TOOL = "vacuum__set_area_mapping"
VACUUM = "vacuum.testing"
TOOL_NAMES = {
    "vacuum__HassVacuumCleanArea",
    "vacuum__HassVacuumReturnToBase",
    "vacuum__HassVacuumStart",
}


@pytest.fixture(autouse=True)
async def setup_integrations(hass: HomeAssistant) -> None:
    """Set up the integrations and expose a vacuum entity."""
    assert await async_setup_component(hass, "homeassistant", {})
    assert await async_setup_component(hass, "intent", {})
    assert await async_setup_component(hass, "vacuum", {})
    assert await async_setup_component(hass, "llm", {})
    hass.states.async_set(ENTITY_ID, "on", {"friendly_name": "Test vacuum"})
    async_expose_entity(hass, "conversation", ENTITY_ID, True)
    await hass.async_block_till_done()


def _llm_context() -> llm.LLMContext:
    """Return an LLM context for the conversation assistant."""
    return llm.LLMContext(
        platform="test_platform",
        context=Context(),
        language="*",
        assistant="conversation",
        device_id=None,
    )


async def _tool_names(hass: HomeAssistant) -> set[str]:
    """Return the names of the tools offered by the vacuum platform."""
    result = await llm_component.async_get_tools(hass, _llm_context(), "assist")
    return {tool.name for tool in result.tools}


async def test_intent_tool_exposed(hass: HomeAssistant) -> None:
    """Test the intent tool is offered for an exposed vacuum entity."""
    result = await llm_component.async_get_tools(hass, _llm_context(), "assist")
    tools = {tool.name: tool for tool in result.tools}
    assert tools.keys() >= TOOL_NAMES

    # A vacuum command runs again on every call, so none of these is idempotent.
    annotations = llm.ToolAnnotations(open_world=False)
    assert {
        name: (tool.title, tool.integration, tool.annotations)
        for name, tool in tools.items()
        if name in TOOL_NAMES
    } == {
        "vacuum__HassVacuumCleanArea": ("Clean area", "vacuum", annotations),
        "vacuum__HassVacuumReturnToBase": (
            "Return vacuum to base",
            "vacuum",
            annotations,
        ),
        "vacuum__HassVacuumStart": ("Start vacuum", "vacuum", annotations),
    }


async def test_intent_tool_not_exposed(hass: HomeAssistant) -> None:
    """Test the intent tool is hidden when no vacuum entity is exposed."""
    async_expose_entity(hass, "conversation", ENTITY_ID, False)
    assert not TOOL_NAMES & await _tool_names(hass)
    assert vacuum_llm.async_get_tools(hass, _llm_context(), "assist") is None


async def test_no_tools_for_other_api(hass: HomeAssistant) -> None:
    """Test the platform returns None for an unsupported API."""
    assert vacuum_llm.async_get_tools(hass, _llm_context(), "other") is None


@pytest.fixture
async def vacuum(
    hass: HomeAssistant, config_flow_fixture: None, area_registry: ar.AreaRegistry
) -> MockVacuumWithCleanArea:
    """Set up two areas, a vacuum that can clean areas, and one that cannot."""
    area_registry.async_create("Kitchen")
    area_registry.async_create("Living room")
    mock_vacuum = MockVacuumWithCleanArea(name="Testing", entity_id=VACUUM)
    config_entry = MockConfigEntry(domain="test")
    config_entry.add_to_hass(hass)
    mock_integration(
        hass,
        MockModule(
            "test",
            async_setup_entry=help_async_setup_entry_init,
            async_unload_entry=help_async_unload_entry,
        ),
    )
    setup_test_component_platform(
        hass,
        DOMAIN,
        [mock_vacuum, MockVacuum(name="Plain", entity_id="vacuum.plain")],
        from_config_entry=True,
    )
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    return mock_vacuum


async def _async_call_tool(
    hass: HomeAssistant, tool_name: str, tool_args: dict[str, Any]
) -> llm.ToolResult:
    """Call a tool of the Home Assistant API."""
    llm_context = _llm_context()
    result = await llm_component.async_get_tools(
        hass, llm_context, llm.LLM_API_HOME_ASSISTANT
    )
    tool = next(tool for tool in result.tools if tool.name == tool_name)
    return await tool.async_call(hass, llm.ToolInput(tool_name, tool_args), llm_context)


async def test_home_assistant_api_tools(
    hass: HomeAssistant, snapshot: SnapshotAssertion
) -> None:
    """Test the tools of the Home Assistant API and their schemas."""
    result = vacuum_llm.async_get_tools(
        hass, _llm_context(), llm.LLM_API_HOME_ASSISTANT
    )
    api = await llm.async_get_api(hass, "assist", _llm_context())

    assert result.prompt is None
    assert {
        tool.name: {
            "title": tool.title,
            "description": tool.description,
            "annotations": tool.annotations,
            "parameters": probatio.to_openapi(
                tool.parameters,
                custom_serializer=api.custom_serializer,
                openapi_version="3.1.0",
            ),
        }
        for tool in result.tools
    } == snapshot


@pytest.mark.usefixtures("vacuum")
async def test_get_segments_without_mapping(
    hass: HomeAssistant, snapshot: SnapshotAssertion
) -> None:
    """Test the segments of a vacuum without an area mapping are returned."""
    result = await _async_call_tool(hass, GET_SEGMENTS_TOOL, {"entity_id": VACUUM})

    assert result == snapshot


@pytest.mark.parametrize(
    ("last_seen_segments", "segments_changed"),
    [
        pytest.param(SEGMENTS, False, id="same_segments"),
        pytest.param(SEGMENTS[::-1], False, id="other_order"),
        pytest.param(SEGMENTS[:2], True, id="segments_changed"),
    ],
)
async def test_get_segments_with_mapping(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    vacuum: MockVacuumWithCleanArea,
    last_seen_segments: list[Segment],
    segments_changed: bool,
) -> None:
    """Test the area mapping of a vacuum is returned."""
    entity_registry.async_update_entity_options(
        VACUUM,
        DOMAIN,
        {
            "area_mapping": {"kitchen": ["seg_1"], "living_room": ["seg_2", "seg_3"]},
            "last_seen_segments": [asdict(segment) for segment in last_seen_segments],
        },
    )

    result = await _async_call_tool(hass, GET_SEGMENTS_TOOL, {"entity_id": VACUUM})

    assert result.data["areas"] == [
        {"area_id": "kitchen", "segment_ids": ["seg_1"]},
        {"area_id": "living_room", "segment_ids": ["seg_2", "seg_3"]},
    ]
    assert result.data["segments_changed"] is segments_changed


@pytest.mark.parametrize(
    ("areas", "area_mapping"),
    [
        pytest.param(
            [
                {"area_id": "kitchen", "segment_ids": ["seg_1"]},
                {"area_id": "living_room", "segment_ids": ["seg_2", "seg_3"]},
            ],
            {"kitchen": ["seg_1"], "living_room": ["seg_2", "seg_3"]},
            id="two_areas",
        ),
        pytest.param([], {}, id="no_areas"),
    ],
)
async def test_set_area_mapping(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    vacuum: MockVacuumWithCleanArea,
    areas: list[dict[str, Any]],
    area_mapping: dict[str, list[str]],
) -> None:
    """Test the area mapping of a vacuum is replaced."""
    entity_registry.async_update_entity_options(
        VACUUM,
        DOMAIN,
        {
            "area_mapping": {"kitchen": ["seg_5"]},
            "last_seen_segments": [asdict(segment) for segment in SEGMENTS[:2]],
            "other": "kept",
        },
    )

    result = await _async_call_tool(
        hass, SET_AREA_MAPPING_TOOL, {"entity_id": VACUUM, "areas": areas}
    )

    assert result == llm.ToolResult(data={"entity_id": VACUUM, "areas": areas})
    assert entity_registry.async_get(VACUUM).options[DOMAIN] == {
        "area_mapping": area_mapping,
        "last_seen_segments": [asdict(segment) for segment in SEGMENTS],
        "other": "kept",
    }


async def test_get_segments_mapping_set_during_fetch(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    vacuum: MockVacuumWithCleanArea,
) -> None:
    """Test a mapping that is set while the segments are fetched is returned."""

    async def get_segments() -> list[Segment]:
        entity_registry.async_update_entity_options(
            VACUUM,
            DOMAIN,
            {
                "area_mapping": {"kitchen": ["seg_1"]},
                "last_seen_segments": [asdict(segment) for segment in SEGMENTS],
            },
        )
        return SEGMENTS

    with patch.object(vacuum, "async_get_segments", get_segments):
        result = await _async_call_tool(hass, GET_SEGMENTS_TOOL, {"entity_id": VACUUM})

    assert result.data["areas"] == [{"area_id": "kitchen", "segment_ids": ["seg_1"]}]
    assert result.data["segments_changed"] is False


async def test_set_area_mapping_keeps_option_set_during_fetch(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    vacuum: MockVacuumWithCleanArea,
) -> None:
    """Test an option that is set while the segments are fetched is kept."""

    async def get_segments() -> list[Segment]:
        entity_registry.async_update_entity_options(VACUUM, DOMAIN, {"other": "new"})
        return SEGMENTS

    with patch.object(vacuum, "async_get_segments", get_segments):
        await _async_call_tool(
            hass,
            SET_AREA_MAPPING_TOOL,
            {
                "entity_id": VACUUM,
                "areas": [{"area_id": "kitchen", "segment_ids": ["seg_1"]}],
            },
        )

    assert entity_registry.async_get(VACUUM).options[DOMAIN] == {
        "area_mapping": {"kitchen": ["seg_1"]},
        "last_seen_segments": [asdict(segment) for segment in SEGMENTS],
        "other": "new",
    }


@pytest.mark.parametrize(
    ("tool_name", "tool_args"),
    [
        pytest.param(GET_SEGMENTS_TOOL, {}, id="get"),
        pytest.param(
            SET_AREA_MAPPING_TOOL,
            {"areas": [{"area_id": "kitchen", "segment_ids": ["seg_1"]}]},
            id="set",
        ),
    ],
)
async def test_vacuum_removed_during_fetch(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    vacuum: MockVacuumWithCleanArea,
    tool_name: str,
    tool_args: dict[str, Any],
) -> None:
    """Test a vacuum that is removed while the segments are fetched."""

    async def get_segments() -> list[Segment]:
        entity_registry.async_remove(VACUUM)
        await hass.async_block_till_done()
        return SEGMENTS

    with (
        patch.object(vacuum, "async_get_segments", get_segments),
        pytest.raises(HomeAssistantError) as exc_info,
    ):
        await _async_call_tool(hass, tool_name, {"entity_id": VACUUM, **tool_args})

    assert str(exc_info.value) == f"Vacuum '{VACUUM}' not found."


async def test_set_area_mapping_keeps_stored_segment(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    vacuum: MockVacuumWithCleanArea,
) -> None:
    """Test a stored segment that the vacuum does not report now is accepted."""
    entity_registry.async_update_entity_options(
        VACUUM, DOMAIN, {"area_mapping": {"kitchen": ["other_map_1"]}}
    )
    areas = [
        {"area_id": "kitchen", "segment_ids": ["other_map_1"]},
        {"area_id": "living_room", "segment_ids": ["seg_1"]},
    ]

    result = await _async_call_tool(
        hass, SET_AREA_MAPPING_TOOL, {"entity_id": VACUUM, "areas": areas}
    )

    assert result == llm.ToolResult(data={"entity_id": VACUUM, "areas": areas})
    assert entity_registry.async_get(VACUUM).options[DOMAIN]["area_mapping"] == {
        "kitchen": ["other_map_1"],
        "living_room": ["seg_1"],
    }


async def test_set_area_mapping_keeps_segment_id(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    vacuum: MockVacuumWithCleanArea,
) -> None:
    """Test a segment ID with whitespace is stored as the vacuum gives it."""
    vacuum.segments = [Segment(id="room ", name="Room")]

    await _async_call_tool(
        hass,
        SET_AREA_MAPPING_TOOL,
        {
            "entity_id": VACUUM,
            "areas": [{"area_id": "kitchen", "segment_ids": ["room "]}],
        },
    )

    assert entity_registry.async_get(VACUUM).options[DOMAIN]["area_mapping"] == {
        "kitchen": ["room "]
    }


async def test_set_area_mapping_cleans_area(
    hass: HomeAssistant, vacuum: MockVacuumWithCleanArea
) -> None:
    """Test the vacuum can clean an area after the mapping is set."""
    await _async_call_tool(
        hass,
        SET_AREA_MAPPING_TOOL,
        {
            "entity_id": VACUUM,
            "areas": [{"area_id": "living_room", "segment_ids": ["seg_2", "seg_3"]}],
        },
    )

    await hass.services.async_call(
        DOMAIN,
        "clean_area",
        {"entity_id": VACUUM, "cleaning_area_id": ["living_room"]},
        blocking=True,
    )

    assert vacuum.clean_segments_calls == [(["seg_2", "seg_3"], {})]


@pytest.mark.usefixtures("vacuum")
@pytest.mark.parametrize(
    ("tool_name", "tool_args", "error"),
    [
        pytest.param(
            GET_SEGMENTS_TOOL,
            {"entity_id": "vacuum.unknown"},
            "Vacuum 'vacuum.unknown' not found.",
            id="get_not_found",
        ),
        pytest.param(
            GET_SEGMENTS_TOOL,
            {"entity_id": "vacuum.plain"},
            "Vacuum 'vacuum.plain' cannot clean areas.",
            id="get_not_supported",
        ),
        pytest.param(
            SET_AREA_MAPPING_TOOL,
            {"entity_id": "vacuum.unknown", "areas": []},
            "Vacuum 'vacuum.unknown' not found.",
            id="set_not_found",
        ),
        pytest.param(
            SET_AREA_MAPPING_TOOL,
            {"entity_id": "vacuum.plain", "areas": []},
            "Vacuum 'vacuum.plain' cannot clean areas.",
            id="set_not_supported",
        ),
        pytest.param(
            SET_AREA_MAPPING_TOOL,
            {
                "entity_id": VACUUM,
                "areas": [
                    {"area_id": "kitchen", "segment_ids": ["seg_1"]},
                    {"area_id": "kitchen", "segment_ids": ["seg_2"]},
                ],
            },
            "An area is listed more than once.",
            id="set_duplicate_area",
        ),
        pytest.param(
            SET_AREA_MAPPING_TOOL,
            {
                "entity_id": VACUUM,
                "areas": [
                    {"area_id": "kitchen", "segment_ids": ["seg_1"]},
                    {"area_id": "garage", "segment_ids": ["seg_2"]},
                    {"area_id": "attic", "segment_ids": ["seg_3"]},
                ],
            },
            "Areas not found: garage, attic",
            id="set_unknown_areas",
        ),
        pytest.param(
            SET_AREA_MAPPING_TOOL,
            {
                "entity_id": VACUUM,
                "areas": [
                    {"area_id": "kitchen", "segment_ids": ["seg_1", "seg_9"]},
                    {"area_id": "living_room", "segment_ids": ["seg_8", "seg_9"]},
                ],
            },
            "Segments not found: seg_8, seg_9",
            id="set_unknown_segments",
        ),
    ],
)
async def test_segment_tools_errors(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    tool_name: str,
    tool_args: dict[str, Any],
    error: str,
) -> None:
    """Test an error is raised, and no mapping is stored."""
    with pytest.raises(HomeAssistantError) as exc_info:
        await _async_call_tool(hass, tool_name, tool_args)

    assert str(exc_info.value) == error
    assert DOMAIN not in entity_registry.async_get(VACUUM).options


@pytest.mark.parametrize(
    ("tool_name", "tool_args"),
    [
        pytest.param(GET_SEGMENTS_TOOL, {}, id="get_no_entity"),
        pytest.param(
            GET_SEGMENTS_TOOL, {"entity_id": "vacuum"}, id="get_invalid_entity_id"
        ),
        pytest.param(SET_AREA_MAPPING_TOOL, {"entity_id": VACUUM}, id="set_no_areas"),
        pytest.param(
            SET_AREA_MAPPING_TOOL,
            {
                "entity_id": VACUUM,
                "areas": [{"area_id": "kitchen", "segment_ids": []}],
            },
            id="set_no_segments",
        ),
        pytest.param(
            SET_AREA_MAPPING_TOOL,
            {"entity_id": VACUUM, "areas": [{"area_id": "kitchen"}]},
            id="set_no_segment_ids",
        ),
        pytest.param(
            SET_AREA_MAPPING_TOOL,
            {"entity_id": VACUUM, "areas": {"kitchen": ["seg_1"]}},
            id="set_areas_not_a_list",
        ),
    ],
)
async def test_segment_tools_invalid_args(
    hass: HomeAssistant, tool_name: str, tool_args: dict[str, Any]
) -> None:
    """Test invalid arguments are rejected by the tool schemas."""
    with pytest.raises(probatio.Invalid):
        await _async_call_tool(hass, tool_name, tool_args)
