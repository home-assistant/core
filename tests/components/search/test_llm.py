"""Tests for the search LLM tools."""

import probatio
import pytest
from pytest_homeassistant.common import MockConfigEntry, MockUser
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.search import DOMAIN
from homeassistant.components.search.llm import (
    GetRelatedTool,
    SearchTool,
    async_get_tools,
)
from homeassistant.const import EntityStateAttribute
from homeassistant.core import Context, HomeAssistant
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
    floor_registry as fr,
    label_registry as lr,
    llm,
)
from homeassistant.helpers.entity import entity_sources
from homeassistant.setup import async_setup_component
from homeassistant.util.json import JsonObjectType, JsonValueType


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
async def setup_items(
    hass: HomeAssistant,
    search_item_ids: dict[str, str],
    area_registry: ar.AreaRegistry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    floor_registry: fr.FloorRegistry,
    label_registry: lr.LabelRegistry,
) -> dict[str, str]:
    """Add items of every type to the shared search items.

    Returns a stable placeholder for each random device ID.
    """
    assert await async_setup_component(
        hass,
        "automation",
        {
            "automation": [
                {
                    "id": "kitchen_lights",
                    "alias": "Kitchen lights",
                    "triggers": {"trigger": "event", "event_type": "test"},
                    "actions": [],
                },
            ]
        },
    )
    assert await async_setup_component(
        hass,
        "script",
        {"script": {"morning_news": {"alias": "Play news", "sequence": []}}},
    )
    assert await async_setup_component(
        hass,
        "scene",
        {"scene": [{"name": "Kitchen cooking", "entities": {"light.kitchen_1": "on"}}]},
    )

    area_registry.async_update(search_item_ids["area"], aliases={"Cooking room"})
    floor = floor_registry.async_get_floor_by_name("First floor")
    assert floor is not None
    floor_registry.async_update(floor.floor_id, aliases={"Ground level"})
    label_registry.async_create("Kitchen appliances")

    device_registry.async_update_device(
        search_item_ids["device"],
        name="Kitchen sensor",
        manufacturer="Acme",
        model="Multisensor",
    )
    device_registry.async_update_child_device(
        search_item_ids["child_device"], name="Kitchen speaker"
    )

    config_entry = MockConfigEntry(domain="test")
    config_entry.add_to_hass(hass)
    renamed_device = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        identifiers={("test", "hub")},
        name="Hub",
        manufacturer="Acme",
        model="Kitchen hub",
    )
    device_registry.async_update_device(renamed_device.id, name_by_user="Main hub")
    disabled_device = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        identifiers={("test", "disabled")},
        name="Kitchen disabled",
    )
    device_registry.async_update_device(
        disabled_device.id, disabled_by=dr.DeviceEntryDisabler.USER
    )

    for index in range(1, 7):
        hass.states.async_set(
            f"light.kitchen_{index}",
            "on",
            {EntityStateAttribute.FRIENDLY_NAME: f"Kitchen {index}"},
        )
    hass.states.async_set(
        "sensor.kitchen", "21", {EntityStateAttribute.FRIENDLY_NAME: "Kitchen"}
    )
    lamp = entity_registry.async_get_or_create(
        "light", "test", "lamp", suggested_object_id="lamp"
    )
    entity_registry.async_update_entity(lamp.entity_id, aliases=["Counter light"])
    hass.states.async_set(
        lamp.entity_id, "off", {EntityStateAttribute.FRIENDLY_NAME: "Lamp"}
    )
    hass.states.async_set(
        "light.counter_strip",
        "off",
        {EntityStateAttribute.FRIENDLY_NAME: "Counter light strip"},
    )
    entity_registry.async_update_entity(
        "automation.kitchen_lights", aliases=["Cooking lights"]
    )
    entity_registry.async_get_or_create(
        "sensor",
        "test",
        "oven",
        suggested_object_id="kitchen_oven",
        original_name="Kitchen oven",
        disabled_by=er.RegistryEntryDisabler.USER,
    )
    entity_registry.async_get_or_create(
        "script",
        "test",
        "evening_news",
        suggested_object_id="evening_news",
        original_name="Evening news",
        disabled_by=er.RegistryEntryDisabler.USER,
    )

    return {
        search_item_ids["device"]: "<sensor device>",
        search_item_ids["child_device"]: "<child device>",
        renamed_device.id: "<hub device>",
        disabled_device.id: "<disabled device>",
    }


def _ordered(data: JsonObjectType, device_ids: dict[str, str]) -> JsonValueType:
    """Return the result groups with results as ordered pairs and stable IDs.

    The snapshot serializer sorts dict keys, so pairs keep the result order.
    """
    return {
        key: {
            **group,
            "results": [
                [device_ids.get(item_id, item_id), name]
                for item_id, name in group["results"].items()
            ],
        }
        if isinstance(group, dict)
        else group
        for key, group in data.items()
    }


async def test_async_get_tools(
    hass: HomeAssistant, llm_context: llm.LLMContext
) -> None:
    """Test the search tool is only provided for the Home Assistant API."""
    assert async_get_tools(hass, llm_context, llm.LLM_API_ASSIST) is None

    home_assistant_tools = async_get_tools(
        hass, llm_context, llm.LLM_API_HOME_ASSISTANT
    )
    assert home_assistant_tools is not None
    assert [tool.name for tool in home_assistant_tools.tools] == [
        "search__search",
        "search__get_related",
    ]


def test_parameters_openapi(snapshot: SnapshotAssertion) -> None:
    """Test that the tool schema can be exported for LLM clients."""
    assert probatio.to_openapi(SearchTool.parameters) == snapshot


def test_related_parameters_openapi(snapshot: SnapshotAssertion) -> None:
    """Test that the schema of the related tool can be exported for LLM clients."""
    assert probatio.to_openapi(GetRelatedTool.parameters) == snapshot


@pytest.mark.parametrize(
    "tool_args",
    [
        pytest.param({"query": "kitchen"}, id="all_types"),
        pytest.param({"query": "KITCHEN", "type": "entity"}, id="one_type"),
        pytest.param({"query": "kitchen", "type": "entity", "offset": 5}, id="offset"),
        pytest.param({"query": "kitchen", "type": "device"}, id="device_model"),
        pytest.param({"query": "acme", "type": "device"}, id="device_manufacturer"),
        pytest.param({"query": "cooking", "type": "area"}, id="area_alias"),
        pytest.param({"query": "ground"}, id="floor_alias"),
        pytest.param({"query": "counter light"}, id="exact_alias"),
        pytest.param({"query": "counter"}, id="partial_alias"),
        pytest.param({"query": "cooking lights"}, id="automation_alias"),
        pytest.param({"query": "kitchen_lights"}, id="entity_id"),
        pytest.param(
            {"query": "kitchen oven", "include_disabled": True}, id="disabled_entity"
        ),
        pytest.param(
            {"query": "kitchen disabled", "include_disabled": True},
            id="disabled_device",
        ),
        pytest.param(
            {"query": "evening news", "include_disabled": True}, id="disabled_script"
        ),
        pytest.param({"query": "nothing"}, id="no_match"),
    ],
)
async def test_search(
    hass: HomeAssistant,
    llm_context: llm.LLMContext,
    snapshot: SnapshotAssertion,
    setup_items: dict[str, str],
    tool_args: JsonObjectType,
) -> None:
    """Test searching across types."""
    tool = SearchTool()
    result = await tool.async_call(
        hass, llm.ToolInput(tool.name, tool_args), llm_context
    )
    assert result.error is False
    assert _ordered(result.data, setup_items) == snapshot


async def test_search_pages(hass: HomeAssistant, llm_context: llm.LLMContext) -> None:
    """Test searching in pages."""
    for index in range(30):
        hass.states.async_set(f"sensor.pump_{index:02}", "on")
    tool = SearchTool()

    result = await tool.async_call(
        hass, llm.ToolInput(tool.name, {"query": "pump"}), llm_context
    )
    assert result.error is False
    assert result.data["entity"]["total"] == 30
    assert list(result.data["entity"]["results"]) == [
        f"sensor.pump_{index:02}" for index in range(25)
    ]
    assert result.data["entity"]["next_offset"] == 25
    assert result.data["instructions"] == (
        "Each type shows at most 25 results. To get the next results of one type, "
        "call this tool again with the same query, set type to that type, and set "
        "offset to its next_offset."
    )

    result = await tool.async_call(
        hass,
        llm.ToolInput(tool.name, {"query": "pump", "type": "entity", "offset": 25}),
        llm_context,
    )
    assert result.error is False
    assert result.data["entity"]["total"] == 30
    assert list(result.data["entity"]["results"]) == [
        f"sensor.pump_{index:02}" for index in range(25, 30)
    ]
    assert "next_offset" not in result.data["entity"]


async def test_offset_without_type(
    hass: HomeAssistant, llm_context: llm.LLMContext
) -> None:
    """Test an offset requires a type."""
    tool = SearchTool()
    result = await tool.async_call(
        hass, llm.ToolInput(tool.name, {"query": "kitchen", "offset": 5}), llm_context
    )
    assert result == llm.ToolResult(
        data={"error": "Set type to get more results of that type."}, error=True
    )


@pytest.mark.parametrize(
    "tool_args",
    [
        pytest.param({}, id="missing_query"),
        pytest.param({"query": ""}, id="empty_query"),
        pytest.param({"query": "kitchen", "type": "person"}, id="unknown_type"),
        pytest.param({"query": "kitchen", "offset": -1}, id="negative_offset"),
    ],
)
async def test_invalid_parameters(
    hass: HomeAssistant, llm_context: llm.LLMContext, tool_args: JsonObjectType
) -> None:
    """Test invalid arguments are rejected by the schema."""
    tool = SearchTool()
    with pytest.raises(probatio.Invalid):
        await tool.async_call(hass, llm.ToolInput(tool.name, tool_args), llm_context)


async def test_call_through_api(
    hass: HomeAssistant, hass_admin_user: MockUser, llm_context: llm.LLMContext
) -> None:
    """Test the tool is available through the Home Assistant API."""
    assert await async_setup_component(hass, DOMAIN, {})
    assert await async_setup_component(hass, "llm", {})
    llm_context.context = Context(user_id=hass_admin_user.id)

    api = await llm.async_get_api(hass, llm.LLM_API_HOME_ASSISTANT, llm_context)
    tool = next(tool for tool in api.tools if tool.name == "search__search")
    assert tool.integration == DOMAIN
    assert tool.annotations == llm.ToolAnnotations(
        read_only=True, destructive=False, idempotent=True, open_world=False
    )
    assert await api.async_call_tool(
        llm.ToolInput(tool.name, {"query": "kitchen"})
    ) == llm.ToolResult(data={})


@pytest.fixture
async def setup_related(
    hass: HomeAssistant, search_item_ids: dict[str, str]
) -> dict[str, str]:
    """Add an automation, a script and a scene that use the shared search items.

    Returns a stable placeholder for each random ID.
    """
    assert await async_setup_component(
        hass,
        "automation",
        {
            "automation": [
                {
                    "id": "light_on",
                    "alias": "Light on",
                    "triggers": {"trigger": "state", "entity_id": "light.enabled"},
                    "actions": [
                        {
                            "action": "light.turn_on",
                            "target": {
                                "entity_id": "light.gone",
                                "area_id": search_item_ids["area"],
                            },
                        },
                        {
                            "action": "script.turn_on",
                            "target": {"entity_id": "script.wake"},
                        },
                    ],
                }
            ]
        },
    )
    assert await async_setup_component(
        hass,
        "script",
        {
            "script": {
                "wake": {
                    "alias": "Wake",
                    "sequence": [
                        {
                            "action": "light.turn_on",
                            "target": {"device_id": search_item_ids["device"]},
                        }
                    ],
                }
            }
        },
    )
    assert await async_setup_component(
        hass,
        "scene",
        {"scene": [{"name": "Evening", "entities": {"light.enabled": "on"}}]},
    )
    await hass.async_block_till_done()

    return {
        search_item_ids["device"]: "<device>",
        search_item_ids["child_device"]: "<child device>",
        f"test:{hass.config_entries.async_entries('test')[0].entry_id[-4:]}": "<config entry>",
    }


async def _get_related(
    hass: HomeAssistant,
    llm_context: llm.LLMContext,
    placeholders: dict[str, str],
    tool_args: JsonObjectType,
) -> JsonObjectType:
    """Return the related items, with placeholders for the random IDs."""
    item_ids = {placeholder: item_id for item_id, placeholder in placeholders.items()}
    tool = GetRelatedTool()
    tool_args = {
        **tool_args,
        "item_id": item_ids.get(tool_args["item_id"], tool_args["item_id"]),
    }
    result = await tool.async_call(
        hass, llm.ToolInput(tool.name, tool_args), llm_context
    )
    assert result.error is False
    return {
        key: {
            **group,
            "results": {
                placeholders.get(item_id, item_id): name
                for item_id, name in group["results"].items()
            },
        }
        for key, group in result.data.items()
    }


async def test_get_related(
    hass: HomeAssistant, llm_context: llm.LLMContext, setup_related: dict[str, str]
) -> None:
    """Test getting all items that are related to an entity."""
    assert await _get_related(
        hass,
        llm_context,
        setup_related,
        {"item_type": "entity", "item_id": "light.enabled"},
    ) == {
        "area": {"total": 1, "results": {"kitchen": "Kitchen"}},
        "automation": {"total": 1, "results": {"automation.light_on": "Light on"}},
        "config_entry": {"total": 1, "results": {"<config entry>": "Mock Title"}},
        "device": {"total": 1, "results": {"<device>": "Mock Title"}},
        "floor": {"total": 1, "results": {"first_floor": "First floor"}},
        "integration": {"total": 1, "results": {"test": None}},
        "scene": {"total": 1, "results": {"scene.evening": "Evening"}},
    }


@pytest.mark.parametrize(
    ("tool_args", "expected"),
    [
        pytest.param(
            {"item_type": "automation", "item_id": "automation.light_on"},
            {
                "light.enabled": "Mock Title",
                # The automation uses an entity that does not exist
                "light.gone": None,
                "script.wake": "Wake",
            },
            id="automation",
        ),
        pytest.param(
            {"item_type": "scene", "item_id": "scene.evening"},
            {"light.enabled": "Mock Title"},
            id="scene",
        ),
        pytest.param(
            {"item_type": "device", "item_id": "<device>"},
            {"light.child_enabled": "Mock Title Child", "light.enabled": "Mock Title"},
            id="device",
        ),
        pytest.param(
            {"item_type": "device", "item_id": "<device>", "include_disabled": True},
            {
                "light.child_disabled": "Mock Title Child",
                "light.child_enabled": "Mock Title Child",
                "light.disabled": "Mock Title",
                "light.disabled_area_override": "Disabled area override",
                "light.enabled": "Mock Title",
            },
            id="device_include_disabled",
        ),
        pytest.param(
            {"item_type": "config_entry", "item_id": "<config entry>"},
            {"light.child_enabled": "Mock Title Child", "light.enabled": "Mock Title"},
            id="config_entry",
        ),
        pytest.param(
            {"item_type": "integration", "item_id": "test", "include_disabled": False},
            {"light.child_enabled": "Mock Title Child", "light.enabled": "Mock Title"},
            id="integration",
        ),
    ],
)
async def test_get_related_entities(
    hass: HomeAssistant,
    llm_context: llm.LLMContext,
    setup_related: dict[str, str],
    tool_args: JsonObjectType,
    expected: JsonObjectType,
) -> None:
    """Test getting the entities that are related to an item."""
    assert await _get_related(
        hass, llm_context, setup_related, {**tool_args, "type": "entity"}
    ) == {"entity": {"total": len(expected), "results": expected}}


@pytest.mark.parametrize(
    ("tool_args", "expected"),
    [
        pytest.param(
            {"item_type": "script", "item_id": "script.wake", "type": "device"},
            {"device": {"total": 1, "results": {"<device>": "Mock Title"}}},
            id="device_of_script",
        ),
        pytest.param(
            {"item_type": "entity", "item_id": "script.wake", "type": "automation"},
            {
                "automation": {
                    "total": 1,
                    "results": {"automation.light_on": "Light on"},
                }
            },
            id="automation_calling_script",
        ),
        pytest.param(
            {"item_type": "entity", "item_id": "light.gone"},
            {
                "automation": {
                    "total": 1,
                    "results": {"automation.light_on": "Light on"},
                }
            },
            id="automation_using_removed_entity",
        ),
        pytest.param(
            {"item_type": "device", "item_id": "<device>", "type": "script"},
            {"script": {"total": 1, "results": {"script.wake": "Wake"}}},
            id="script_of_device",
        ),
        pytest.param(
            {"item_type": "device", "item_id": "<device>", "type": "device"},
            {"device": {"total": 1, "results": {"<child device>": "Child"}}},
            id="child_device_of_device",
        ),
        pytest.param(
            {"item_type": "area", "item_id": "kitchen", "type": "device"},
            {
                "device": {
                    "total": 2,
                    "results": {"<device>": "Mock Title", "<child device>": "Child"},
                }
            },
            id="devices_of_area",
        ),
        pytest.param(
            {"item_type": "floor", "item_id": "first_floor", "type": "automation"},
            {
                "automation": {
                    "total": 1,
                    "results": {"automation.light_on": "Light on"},
                }
            },
            id="automation_of_floor",
        ),
        pytest.param(
            {"item_type": "entity", "item_id": "light.enabled", "type": "label"},
            {},
            id="no_related_items_of_type",
        ),
        pytest.param(
            {"item_type": "script_blueprint", "item_id": "not_used.yaml"},
            {},
            id="blueprint_not_used",
        ),
    ],
)
async def test_get_related_of_type(
    hass: HomeAssistant,
    llm_context: llm.LLMContext,
    setup_related: dict[str, str],
    tool_args: JsonObjectType,
    expected: JsonObjectType,
) -> None:
    """Test getting the related items of one type."""
    assert await _get_related(hass, llm_context, setup_related, tool_args) == expected


async def test_get_related_group(
    hass: HomeAssistant,
    llm_context: llm.LLMContext,
    entity_registry: er.EntityRegistry,
    setup_related: dict[str, str],
) -> None:
    """Look up a light group from one of its members and back."""
    entry = MockConfigEntry(domain="group", options={"entities": ["light.enabled"]})
    entry.add_to_hass(hass)
    entity_registry.async_get_or_create(
        "light", "group", "bedroom", config_entry=entry, suggested_object_id="bedroom"
    )
    hass.states.async_set("light.bedroom", "on", {"entity_id": ["light.enabled"]})

    assert await _get_related(
        hass,
        llm_context,
        setup_related,
        {"item_type": "entity", "item_id": "light.enabled", "type": "group"},
    ) == {"group": {"total": 1, "results": {"light.bedroom": "bedroom"}}}
    assert await _get_related(
        hass,
        llm_context,
        setup_related,
        {"item_type": "group", "item_id": "light.bedroom", "type": "entity"},
    ) == {"entity": {"total": 1, "results": {"light.enabled": "Mock Title"}}}


async def test_get_related_disabled_group(
    hass: HomeAssistant,
    llm_context: llm.LLMContext,
    entity_registry: er.EntityRegistry,
    setup_related: dict[str, str],
) -> None:
    """Include disabled groups when checking references before a rename."""
    entry = MockConfigEntry(domain="group", options={"entities": ["light.enabled"]})
    entry.add_to_hass(hass)
    entity_registry.async_get_or_create(
        "light",
        "group",
        "bedroom",
        config_entry=entry,
        suggested_object_id="bedroom",
        original_name="Bedroom",
        disabled_by=er.RegistryEntryDisabler.USER,
    )
    args = {"item_type": "entity", "item_id": "light.enabled", "type": "group"}
    assert await _get_related(hass, llm_context, setup_related, args) == {}
    assert await _get_related(
        hass, llm_context, setup_related, {**args, "include_disabled": True}
    ) == {"group": {"total": 1, "results": {"light.bedroom": "Bedroom"}}}


async def test_get_related_yaml_integration(
    hass: HomeAssistant,
    llm_context: llm.LLMContext,
) -> None:
    """Look up an integration loaded only through a YAML platform."""
    hass.config.components.add("random.sensor")
    entity_sources(hass)["sensor.random"] = {"domain": "random"}
    hass.states.async_set("sensor.random", "1")
    assert await _get_related(
        hass,
        llm_context,
        {},
        {"item_type": "integration", "item_id": "random", "type": "entity"},
    ) == {"entity": {"total": 1, "results": {"sensor.random": "random"}}}


async def test_get_related_short_entry_ids(
    hass: HomeAssistant, llm_context: llm.LLMContext, entity_registry: er.EntityRegistry
) -> None:
    """Use the same unambiguous entry IDs as the config tools."""
    entry = MockConfigEntry(domain="test", entry_id="01J00000000000000000001001")
    entry.add_to_hass(hass)
    other = MockConfigEntry(domain="test", entry_id="01J00000000000000000011001")
    other.add_to_hass(hass)
    entity = entity_registry.async_get_or_create(
        "sensor", "test", "temperature", config_entry=entry
    )
    tool = GetRelatedTool()
    result = await tool.async_call(
        hass,
        llm.ToolInput(tool.name, {"item_type": "entity", "item_id": entity.entity_id}),
        llm_context,
    )
    assert result.data["config_entry"]["results"] == {"test:01001": entry.title}

    ambiguous = await tool.async_call(
        hass,
        llm.ToolInput(tool.name, {"item_type": "config_entry", "item_id": "test:1001"}),
        llm_context,
    )
    assert ambiguous.error

    # The ID already returned to the model remains valid after the collision disappears.
    await hass.config_entries.async_remove(other.entry_id)
    result = await tool.async_call(
        hass,
        llm.ToolInput(
            tool.name, {"item_type": "config_entry", "item_id": "test:01001"}
        ),
        llm_context,
    )
    assert result.data["entity"]["results"] == {entity.entity_id: None}


async def test_get_related_pages(
    hass: HomeAssistant,
    llm_context: llm.LLMContext,
    entity_registry: er.EntityRegistry,
    setup_related: dict[str, str],
) -> None:
    """Test getting the related items in pages."""
    config_entry = hass.config_entries.async_entries("test")[0]
    for index in range(55):
        entity_registry.async_get_or_create(
            "sensor",
            "test",
            f"sensor_{index:02}",
            suggested_object_id=f"sensor_{index:02}",
            config_entry=config_entry,
        )
    tool = GetRelatedTool()
    tool_args = {"item_type": "config_entry", "item_id": config_entry.entry_id}

    result = await tool.async_call(
        hass, llm.ToolInput(tool.name, tool_args), llm_context
    )
    assert result.error is False
    assert result.data["entity"]["total"] == 57
    assert list(result.data["entity"]["results"]) == [
        "light.child_enabled",
        "light.enabled",
        *(f"sensor.sensor_{index:02}" for index in range(48)),
    ]
    assert result.data["entity"]["next_offset"] == 50
    assert result.data["instructions"] == (
        "Each type shows at most 50 results. To get the next results of one type, "
        "call this tool again with the same item, set type to that type, and set "
        "offset to its next_offset."
    )

    result = await tool.async_call(
        hass,
        llm.ToolInput(tool.name, {**tool_args, "type": "entity", "offset": 50}),
        llm_context,
    )
    assert result == llm.ToolResult(
        data={
            "entity": {
                "total": 57,
                "results": {
                    f"sensor.sensor_{index:02}": None for index in range(48, 55)
                },
            }
        }
    )


@pytest.mark.parametrize(
    ("tool_args", "error"),
    [
        pytest.param(
            {"item_type": "entity", "item_id": "light.enabled", "offset": 50},
            "Set type to get more results of that type.",
            id="offset_without_type",
        ),
        pytest.param(
            {"item_type": "entity", "item_id": "light.unknown"},
            "The entity 'light.unknown' does not exist.",
            id="unknown_entity",
        ),
        pytest.param(
            {"item_type": "entity", "item_id": "unknown"},
            "The entity 'unknown' does not exist.",
            id="invalid_entity_id",
        ),
        pytest.param(
            {"item_type": "automation", "item_id": "light.enabled"},
            "The automation 'light.enabled' does not exist.",
            id="entity_of_other_type",
        ),
        pytest.param(
            {"item_type": "group", "item_id": "scene.evening"},
            "The group 'scene.evening' does not exist.",
            id="scene_is_not_a_group",
        ),
        pytest.param(
            {"item_type": "script", "item_id": "script.unknown"},
            "The script 'script.unknown' does not exist.",
            id="unknown_script",
        ),
        pytest.param(
            {"item_type": "device", "item_id": "unknown"},
            "The device 'unknown' does not exist.",
            id="unknown_device",
        ),
        pytest.param(
            {"item_type": "area", "item_id": "unknown"},
            "The area 'unknown' does not exist.",
            id="unknown_area",
        ),
        pytest.param(
            {"item_type": "floor", "item_id": "unknown"},
            "The floor 'unknown' does not exist.",
            id="unknown_floor",
        ),
        pytest.param(
            {"item_type": "label", "item_id": "unknown"},
            "The label 'unknown' does not exist.",
            id="unknown_label",
        ),
        pytest.param(
            {"item_type": "config_entry", "item_id": "unknown"},
            "The config_entry 'unknown' does not exist.",
            id="unknown_config_entry",
        ),
        pytest.param(
            {"item_type": "integration", "item_id": "unknown"},
            "The integration 'unknown' does not exist.",
            id="unknown_integration",
        ),
    ],
)
async def test_get_related_error(
    hass: HomeAssistant,
    llm_context: llm.LLMContext,
    setup_related: dict[str, str],
    tool_args: JsonObjectType,
    error: str,
) -> None:
    """Test getting the related items of an item that does not exist."""
    tool = GetRelatedTool()
    result = await tool.async_call(
        hass, llm.ToolInput(tool.name, tool_args), llm_context
    )
    assert result == llm.ToolResult(data={"error": error}, error=True)


@pytest.mark.parametrize(
    "tool_args",
    [
        pytest.param({"item_type": "entity"}, id="missing_item_id"),
        pytest.param({"item_id": "light.enabled"}, id="missing_item_type"),
        pytest.param({"item_type": "entity", "item_id": ""}, id="empty_item_id"),
        pytest.param(
            {"item_type": "dashboard", "item_id": "lovelace"}, id="unknown_item_type"
        ),
        pytest.param(
            {"item_type": "entity", "item_id": "light.enabled", "type": "dashboard"},
            id="unknown_type",
        ),
        pytest.param(
            {"item_type": "entity", "item_id": "light.enabled", "offset": -1},
            id="negative_offset",
        ),
    ],
)
async def test_get_related_invalid_parameters(
    hass: HomeAssistant, llm_context: llm.LLMContext, tool_args: JsonObjectType
) -> None:
    """Test invalid arguments are rejected by the schema."""
    tool = GetRelatedTool()
    with pytest.raises(probatio.Invalid):
        await tool.async_call(hass, llm.ToolInput(tool.name, tool_args), llm_context)
