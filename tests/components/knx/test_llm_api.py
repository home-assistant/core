"""Tests for the KNX LLM API."""

import asyncio
from dataclasses import fields
from datetime import UTC, date, datetime, time
import json
from typing import Any, override
from unittest.mock import AsyncMock, Mock, patch

from knx_telegram_store.mcp import (
    QueryTelegramsInput,
    QueryTelegramsResult,
    TelegramSummary,
)
import probatio
from probatio import to_openapi
import pytest
from pytest_homeassistant.common import MockUser
from xknx.dpt import DPTArray, DPTTime

from homeassistant.components.knx import llm_api
from homeassistant.components.knx.const import (
    CONF_KNX_EXPOSE,
    DOMAIN,
    KNX_ADDRESS,
    KNX_MODULE_KEY,
)
from homeassistant.components.knx.project import STORAGE_KEY as KNX_PROJECT_STORAGE_KEY
from homeassistant.components.knx.schema import SwitchSchema
from homeassistant.components.knx.storage.entity_suggestions.base import (
    SuggestionProvider,
)
from homeassistant.components.knx.storage.entity_suggestions.const import (
    PlatformSuggestion,
    ProviderResult,
    ProviderSuggestion,
    SuggestedGroupAddress,
    SuggestedRegistryOptions,
)
from homeassistant.const import (
    CONF_ATTRIBUTE,
    CONF_ENTITY_ID,
    CONF_NAME,
    CONF_TYPE,
    STATE_ON,
)
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import HomeAssistantError, Unauthorized
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
    llm,
)

from .conftest import KNXTestKit

_BUS_TOOLS = {
    "knx__read_group_value",
    "knx__send_group_value_read",
    "knx__send_group_value_write",
}
# The complete set, asserted exactly: a subset check cannot notice a tool that
# silently stops being registered. `list_locations` is deliberately absent - it
# returns the whole nested tree at once; `list_spaces` is its paginated form.
_EXPECTED_TOOLS = {
    "knx__count_telegrams",
    "knx__create_device",
    "knx__create_entity",
    "knx__decode_payload",
    "knx__delete_device",
    "knx__delete_entity",
    "knx__delete_expose",
    "knx__describe_dpt",
    "knx__describe_channel",
    "knx__describe_entity_group_addresses",
    "knx__describe_function",
    "knx__describe_group_address",
    "knx__describe_space",
    "knx__encode_value",
    "knx__find_similar_channels",
    "knx__get_connection_status",
    "knx__get_entity_config",
    "knx__get_entity_schema",
    "knx__get_expose_config",
    "knx__get_last_values",
    "knx__get_project_info",
    "knx__get_store_capabilities",
    "knx__get_store_stats",
    "knx__get_topology",
    "knx__list_channels",
    "knx__list_communication_objects",
    "knx__list_devices",
    "knx__list_dpts",
    "knx__list_entities",
    "knx__list_entity_suggestions",
    "knx__list_exposes",
    "knx__list_functions",
    "knx__list_group_address_usage",
    "knx__list_spaces",
    "knx__list_group_addresses",
    "knx__query_telegrams",
    "knx__update_entity",
    "knx__update_expose",
    "knx__validate_entity",
    "knx__validate_expose",
    *_BUS_TOOLS,
}


def _mock_knx(
    *,
    store: object | None = None,
    project: dict | None = None,
    xknx: object | None = None,
) -> Mock:
    """A KNX module mock exposing the handles the tools use."""
    knx = Mock()
    knx.telegrams.store = store
    knx.project.get_knxproject = AsyncMock(return_value=project)
    knx.xknx = xknx
    return knx


def _llm_context(user_id: str | None = None) -> llm.LLMContext:
    return llm.LLMContext(
        platform="knx",
        context=Context(user_id=user_id),
        language="en",
        assistant="conversation",
        device_id=None,
    )


def _tool(tools: list[llm.Tool], name: str) -> llm.Tool:
    return next(tool for tool in tools if tool.name == name)


def _telegram_summary(destination: str) -> TelegramSummary:
    return TelegramSummary(
        timestamp="2026-08-27T12:00:00+00:00",
        source="1.1.1",
        destination=destination,
        telegramtype="GroupValueWrite",
        direction="Incoming",
        dpt=None,
        value=1,
        value_numeric=None,
        raw_data="01",
        source_name=None,
        destination_name=None,
    )


async def _api_instance(hass: HomeAssistant, admin_user: MockUser) -> llm.APIInstance:
    """The registered KNX API, as a conversation agent or MCP client gets it."""
    return await llm.async_get_api(
        hass, llm_api.LLM_API_ID, _llm_context(admin_user.id)
    )


async def test_llm_api_registered_after_setup(
    hass: HomeAssistant, knx: KNXTestKit, hass_admin_user: MockUser
) -> None:
    """Setup registers the API with all tools; unload deregisters it."""
    await knx.setup_integration()

    instance = await _api_instance(hass, hass_admin_user)
    assert {tool.name for tool in instance.tools} == _EXPECTED_TOOLS

    await hass.config_entries.async_unload(knx.mock_config_entry.entry_id)
    await hass.async_block_till_done()
    with pytest.raises(HomeAssistantError, match="not found"):
        await llm.async_get_api(hass, llm_api.LLM_API_ID, _llm_context())


@pytest.mark.parametrize("with_user", [False, True], ids=["no_user", "non_admin"])
async def test_llm_api_requires_admin(
    hass: HomeAssistant,
    knx: KNXTestKit,
    hass_read_only_user: MockUser,
    with_user: bool,
) -> None:
    """Only an admin user gets the API, e.g. in a conversation agent."""
    await knx.setup_integration()

    context = _llm_context(hass_read_only_user.id if with_user else None)
    with pytest.raises(Unauthorized):
        await llm.async_get_api(hass, llm_api.LLM_API_ID, context)


@pytest.mark.parametrize(
    ("tool_name", "read_only", "destructive", "idempotent", "open_world"),
    [
        pytest.param("knx__query_telegrams", True, False, True, False, id="store_read"),
        pytest.param("knx__list_dpts", True, False, True, False, id="dpt_lookup"),
        pytest.param("knx__get_topology", True, False, True, False, id="project_read"),
        pytest.param("knx__list_spaces", True, False, True, False, id="spaces_read"),
        pytest.param("knx__describe_space", True, False, True, False, id="space_read"),
        pytest.param(
            "knx__find_similar_channels", True, False, True, False, id="channel_read"
        ),
        pytest.param("knx__read_group_value", False, False, True, True, id="bus_read"),
        pytest.param(
            "knx__send_group_value_read",
            False,
            False,
            True,
            True,
            id="bus_read_request",
        ),
        pytest.param(
            "knx__send_group_value_write", False, True, False, True, id="bus_write"
        ),
        pytest.param(
            "knx__list_entity_suggestions", True, False, True, False, id="suggestions"
        ),
        pytest.param("knx__validate_entity", True, False, True, False, id="validate"),
        pytest.param(
            "knx__create_entity", False, False, False, False, id="create_entity"
        ),
        pytest.param(
            "knx__create_device", False, False, False, False, id="create_device"
        ),
        pytest.param(
            "knx__list_entities", True, False, True, False, id="list_entities"
        ),
        pytest.param(
            "knx__update_entity", False, True, True, False, id="update_entity"
        ),
        pytest.param(
            "knx__delete_entity", False, True, False, False, id="delete_entity"
        ),
        pytest.param(
            "knx__delete_device", False, True, False, False, id="delete_device"
        ),
        pytest.param("knx__list_exposes", True, False, True, False, id="list_exposes"),
        pytest.param(
            "knx__get_expose_config", True, False, True, False, id="get_expose_config"
        ),
        pytest.param(
            "knx__validate_expose", True, False, True, False, id="validate_expose"
        ),
        pytest.param(
            "knx__update_expose", False, True, False, True, id="update_expose"
        ),
        pytest.param(
            "knx__delete_expose", False, True, False, False, id="delete_expose"
        ),
    ],
)
async def test_tools_declare_their_safety_hints(
    hass: HomeAssistant,
    knx: KNXTestKit,
    tool_name: str,
    read_only: bool,
    destructive: bool,
    idempotent: bool,
    open_world: bool,
    hass_admin_user: MockUser,
) -> None:
    """The MCP server forwards these, and the defaults claim the least safe case."""
    await knx.setup_integration()
    instance = await _api_instance(hass, hass_admin_user)

    tool = _tool(instance.tools, tool_name)
    assert tool.integration == "knx"
    assert tool.title  # forwarded by the MCP server as the display name
    assert tool.annotations == llm.ToolAnnotations(
        read_only=read_only,
        destructive=destructive,
        idempotent=idempotent,
        open_world=open_world,
    )


def test_schema_from_dataclass_defaults_and_descriptions() -> None:
    """Optional fields carry defaults and their library metadata descriptions.

    The libraries document parameters in `dataclasses.field` metadata, which
    probatio's `DataclassSchema` does not read, so `llm_api` carries them over.
    """
    tool = _tool(llm_api._build_tools(_mock_knx()), "knx__query_telegrams")

    properties = to_openapi(tool.parameters)["properties"]
    # Compared against the library's own metadata rather than a copy of its
    # wording, which a library bump would otherwise break.
    limit_field = next(
        field for field in fields(QueryTelegramsInput) if field.name == "limit"
    )
    assert properties["limit"]["description"] == limit_field.metadata["description"]
    assert all("description" in prop for prop in properties.values())

    # Omitted optional fields are filled with their dataclass defaults.
    result = tool.parameters({})
    assert isinstance(result, QueryTelegramsInput)
    assert result.limit == 100
    assert result.order_descending is True
    assert result.sources == []


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        pytest.param({"main": 9}, 9, id="given"),
        pytest.param({}, None, id="nullable_default"),
    ],
)
def test_schema_nullable_field(args: dict[str, Any], expected: int | None) -> None:
    """A nullable field defaults to None instead of being rejected."""
    tool = _tool(llm_api._build_tools(_mock_knx()), "knx__list_dpts")
    assert tool.parameters(args).main == expected


def test_schema_validates_types_without_coercing() -> None:
    """Probatio type-checks, so a stringified number is an error, not an int."""
    tool = _tool(llm_api._build_tools(_mock_knx()), "knx__list_dpts")
    with pytest.raises(probatio.Invalid):
        tool.parameters({"main": "9"})


@pytest.mark.parametrize(
    ("value", "expected", "expected_type"),
    [
        (True, True, bool),
        (5, 5, int),
        (5.5, 5.5, float),
        ("on", "on", str),
        # A numeric-looking string stays text - DPT 16.000 sends exactly that.
        ("5", "5", str),
        ("21.5", "21.5", str),
        ([1, 2], [1, 2], list),
    ],
)
def test_schema_union_preserves_numeric_types(
    value: object, expected: object, expected_type: type
) -> None:
    """A `bool | int | float | ...` union field keeps each type distinct."""
    tool = _tool(
        llm_api._build_tools(_mock_knx()),
        "knx__send_group_value_write",
    )
    result = tool.parameters({"group_address": "1/2/3", "value": value})
    assert result.value == expected
    assert type(result.value) is expected_type


@pytest.mark.parametrize(
    ("tool_name", "parameter", "expected"),
    [
        (
            "knx__query_telegrams",
            "limit",
            {"type": "integer", "minimum": 1, "maximum": 1000},
        ),
        (
            "knx__query_telegrams",
            "dpt_mains",
            {"type": "array", "items": {"type": "integer"}},
        ),
        ("knx__list_dpts", "main", {"type": "integer", "nullable": True}),
        (
            "knx__decode_payload",
            "payload",
            {
                "anyOf": [
                    {"type": "array", "items": {"type": "integer"}},
                    {"type": "integer"},
                ]
            },
        ),
    ],
)
def test_integer_parameters_are_typed_for_the_llm(
    tool_name: str, parameter: str, expected: dict[str, Any]
) -> None:
    """Integer fields must not be advertised to the model as strings."""
    tool = _tool(llm_api._build_tools(_mock_knx()), tool_name)
    converted = to_openapi(tool.parameters)["properties"][parameter]
    assert {
        key: value
        for key, value in converted.items()
        if key not in ("description", "default")
    } == expected


@pytest.mark.parametrize(
    ("result", "expected"),
    [
        ({"a": 1}, {"a": 1}),  # mapping passes through unchanged
        (5, {"result": 5}),  # bare scalar is wrapped
        ("text", {"result": "text"}),
        (None, {"result": None}),
    ],
)
def test_serialize_always_returns_an_object(result: object, expected: dict) -> None:
    """`_serialize` wraps non-dataclass, non-list, non-dict results."""
    assert llm_api._serialize(result) == expected


def test_serialize_result_is_json_encodable() -> None:
    """A decoded DPT 10/11/19 value must not leak non-JSON objects.

    Such a value is an xknx `KNXTime`/`KNXDate`/`KNXDateTime` holding a
    `KNXDay` enum. `asdict` leaves the enum in place, which the MCP server's
    plain `json.dumps` cannot encode.
    """
    telegram = TelegramSummary(
        timestamp="2026-08-10T12:00:00+00:00",
        source="1.1.1",
        destination="1/1/1",
        telegramtype="GroupValueWrite",
        direction="Incoming",
        dpt="10.001",
        value=DPTTime.from_knx(DPTArray((0x0C, 0x1E, 0x2D))),
        value_numeric=None,
        raw_data="0c1e2d",
        source_name="Sensor",
        destination_name="Clock",
    )
    result = llm_api._serialize(
        QueryTelegramsResult(
            telegrams=[telegram],
            total_count=1,
            offset=0,
            next_offset=None,
            limit_reached=False,
        )
    )

    assert result["telegrams"][0]["value"] == {
        "hour": 12,
        "minutes": 30,
        "seconds": 45,
        "day": 0,
    }
    json.dumps(result)  # must not raise


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (datetime(2026, 8, 10, 12, 0, tzinfo=UTC), "2026-08-10T12:00:00+00:00"),
        (date(2026, 8, 10), "2026-08-10"),
        (time(12, 30), "12:30:00"),
        ({1, 2}, [1, 2]),
        ((1, 2), [1, 2]),
    ],
)
def test_serialize_normalizes_nested_containers(
    value: object, expected: object
) -> None:
    """Nested dates, times and non-list sequences become JSON primitives."""
    result = llm_api._serialize({"v": value})
    assert result["v"] == expected
    json.dumps(result)  # must not raise


@pytest.mark.parametrize(
    ("tool_name", "args"),
    [
        pytest.param("knx__list_dpts", {"limit": -1}, id="negative_limit"),
        pytest.param("knx__list_dpts", {"limit": 0}, id="zero_limit"),
        pytest.param("knx__list_dpts", {"limit": 1001}, id="limit_above_maximum"),
        pytest.param("knx__list_dpts", {"offset": -1}, id="negative_offset"),
        pytest.param(
            "knx__list_channels", {"limit": 1001}, id="channels_limit_above_maximum"
        ),
        pytest.param(
            "knx__list_spaces", {"limit": 1001}, id="spaces_limit_above_maximum"
        ),
        pytest.param("knx__list_spaces", {"offset": -1}, id="spaces_negative_offset"),
        pytest.param(
            "knx__find_similar_channels",
            {"device_address": "1.1.1", "channel_identifier": "CH-1", "limit": 1001},
            id="similar_channels_limit_above_maximum",
        ),
        pytest.param(
            "knx__list_exposes", {"limit": 1001}, id="exposes_limit_above_maximum"
        ),
        pytest.param("knx__list_exposes", {"offset": -1}, id="exposes_negative_offset"),
        pytest.param(
            "knx__query_telegrams", {"delta_before_ms": -1}, id="negative_delta_before"
        ),
        pytest.param(
            "knx__query_telegrams", {"delta_after_ms": -1}, id="negative_delta_after"
        ),
    ],
)
def test_pagination_bounds_are_enforced(tool_name: str, args: dict[str, Any]) -> None:
    """A negative limit disables pagination in the libraries - reject it here."""
    tool = _tool(llm_api._build_tools(_mock_knx()), tool_name)
    with pytest.raises(probatio.Invalid):
        tool.parameters(args)


def test_pagination_bounds_are_advertised_to_the_llm() -> None:
    """The model needs to see the bounds, not just be rejected by them."""
    tool = _tool(llm_api._build_tools(_mock_knx()), "knx__list_dpts")
    properties = to_openapi(tool.parameters)["properties"]
    assert properties["limit"]["minimum"] == 1
    assert properties["limit"]["maximum"] == 1000
    assert properties["offset"]["minimum"] == 0


def test_schema_required_field_is_enforced() -> None:
    """A field without a default (ad-hoc arg) is required."""
    tool = _tool(llm_api._build_tools(_mock_knx()), "knx__describe_dpt")
    with pytest.raises(probatio.Invalid):
        tool.parameters({})


async def test_describe_dpt_tool_call(
    hass: HomeAssistant, knx: KNXTestKit, hass_admin_user: MockUser
) -> None:
    """A DPT tool needs no KNX runtime state and returns a serialized result."""
    await knx.setup_integration()
    instance = await _api_instance(hass, hass_admin_user)

    result = (
        await instance.async_call_tool(
            llm.ToolInput(tool_name="knx__describe_dpt", tool_args={"dpt": "9.001"})
        )
    ).data
    assert result["found"] is True
    assert result["dpt"]["dpt"] == "9.001"
    assert result["dpt"]["unit"] == "°C"


async def test_query_telegrams_tool_call(
    hass: HomeAssistant, knx: KNXTestKit, hass_admin_user: MockUser
) -> None:
    """The store tool passes a typed input to the library and serializes the result."""
    lib_result = QueryTelegramsResult(
        telegrams=[], total_count=0, offset=0, next_offset=None, limit_reached=False
    )

    # The patch has to span setup: the tools are built once when the API is
    # registered, and each one captures its library function then.
    with patch.object(
        llm_api.kts_mcp, "query_telegrams", AsyncMock(return_value=lib_result)
    ) as query:
        await knx.setup_integration()
        instance = await _api_instance(hass, hass_admin_user)
        result = (
            await instance.async_call_tool(
                llm.ToolInput(tool_name="knx__query_telegrams", tool_args={"limit": 5})
            )
        ).data

    assert query.await_args.args[0] is hass.data[KNX_MODULE_KEY].telegrams.store
    # The schema constructs the library input, so the tool never builds one.
    assert isinstance(query.await_args.args[1], QueryTelegramsInput)
    assert query.await_args.args[1].limit == 5
    assert result["total_count"] == 0


async def test_store_tool_without_store_raises(hass: HomeAssistant) -> None:
    """A store tool errors clearly when the telegram store is unavailable."""
    tool = _tool(
        llm_api._build_tools(_mock_knx(store=None)),
        "knx__get_store_stats",
    )
    with pytest.raises(
        HomeAssistantError, match="llm_telegram_store_unavailable"
    ) as err:
        await tool.async_call(
            hass,
            llm.ToolInput(tool_name="knx__get_store_stats", tool_args={}),
            _llm_context(),
        )
    assert err.value.translation_key == "llm_telegram_store_unavailable"


async def test_project_tool_without_project_raises(
    hass: HomeAssistant, knx: KNXTestKit, hass_admin_user: MockUser
) -> None:
    """A project tool errors clearly when no ETS project is loaded.

    The `load_knxproj` fixture is deliberately absent, so this is the state of
    an installation that never uploaded one.
    """
    await knx.setup_integration()
    instance = await _api_instance(hass, hass_admin_user)

    with pytest.raises(HomeAssistantError, match="No ETS project is loaded") as err:
        await instance.async_call_tool(
            llm.ToolInput(tool_name="knx__get_project_info", tool_args={})
        )
    assert err.value.translation_key == "llm_no_project_loaded"


async def test_bus_write_tool_call_reaches_the_bus(
    hass: HomeAssistant, knx: KNXTestKit, hass_admin_user: MockUser
) -> None:
    """A bus tool called through the registered API sends a telegram."""
    await knx.setup_integration()
    instance = await _api_instance(hass, hass_admin_user)

    result = await instance.async_call_tool(
        llm.ToolInput(
            tool_name="knx__send_group_value_write",
            tool_args={
                "group_address": "1/2/3",
                "value": 21.5,
                "value_type": "temperature",
            },
        )
    )

    await knx.assert_write("1/2/3", (0x0C, 0x33))
    # APIInstance.async_call_tool wraps a tool's return value in a ToolResult.
    assert result.data["group_address"] == "1/2/3"
    assert result.data["queued"] is True


@pytest.mark.parametrize(
    ("tool_name", "tool_args"),
    [
        pytest.param(
            "knx__encode_value",
            {"value": 1, "value_type": "not_a_dpt"},
            id="unknown_value_type",
        ),
        pytest.param(
            "knx__encode_value",
            {"value": "abc", "value_type": "temperature"},
            id="unencodable_value",
        ),
    ],
)
async def test_library_errors_become_translated_tool_errors(
    hass: HomeAssistant,
    knx: KNXTestKit,
    tool_name: str,
    tool_args: dict[str, Any],
    hass_admin_user: MockUser,
) -> None:
    """A library exception is reported to the model as a KNX tool failure."""
    await knx.setup_integration()
    instance = await _api_instance(hass, hass_admin_user)

    with pytest.raises(HomeAssistantError) as err:
        await instance.async_call_tool(
            llm.ToolInput(tool_name=tool_name, tool_args=tool_args)
        )
    assert err.value.translation_key == "llm_tool_failed"


@pytest.mark.parametrize(
    ("tool_args", "expected_count", "expected_next_offset"),
    [
        pytest.param({}, 100, 100, id="first_page"),
        pytest.param({"limit": 50, "offset": 2480}, 20, None, id="last_page"),
    ],
)
async def test_get_last_values_is_paginated(
    hass: HomeAssistant,
    tool_args: dict[str, Any],
    expected_count: int,
    expected_next_offset: int | None,
) -> None:
    """The library returns one entry per group address without a limit."""
    telegrams = [_telegram_summary(f"1/1/{index}") for index in range(2500)]
    knx = _mock_knx(store=Mock())

    with patch.object(
        llm_api.kts_mcp, "get_last_values", AsyncMock(return_value=telegrams)
    ):
        tool = _tool(llm_api._build_tools(knx), "knx__get_last_values")
        result = (
            await tool.async_call(
                hass,
                llm.ToolInput(tool_name="knx__get_last_values", tool_args=tool_args),
                _llm_context(),
            )
        ).data

    assert len(result["telegrams"]) == expected_count
    assert result["total_count"] == 2500
    assert result["next_offset"] == expected_next_offset


async def test_get_last_values_is_ordered(hass: HomeAssistant) -> None:
    """The backend query has no ORDER BY, so paging needs a stable sort."""
    telegrams = [_telegram_summary(f"1/1/{index}") for index in (3, 1, 2)]
    knx = _mock_knx(store=Mock())

    with patch.object(
        llm_api.kts_mcp, "get_last_values", AsyncMock(return_value=telegrams)
    ):
        tool = _tool(llm_api._build_tools(knx), "knx__get_last_values")
        result = (
            await tool.async_call(
                hass,
                llm.ToolInput(tool_name="knx__get_last_values", tool_args={}),
                _llm_context(),
            )
        ).data

    assert [telegram["destination"] for telegram in result["telegrams"]] == [
        "1/1/1",
        "1/1/2",
        "1/1/3",
    ]


async def test_get_topology_is_paginated_by_line(hass: HomeAssistant) -> None:
    """Xknxproject returns the whole topology at once, which a large bus makes huge.

    Paging on areas cannot bound it: KNX allows at most 16 of them, so any
    sensible page size covers them all and each one still carries every line
    and device address it holds. Lines are the unit that actually splits.
    """
    project = {
        "topology": {
            str(area): {
                "name": f"Area {area}",
                "description": "",
                "lines": {
                    str(line): {
                        "name": f"Line {area}.{line}",
                        "medium_type": "TP",
                        "description": "",
                        "devices": {},
                    }
                    for line in range(4)
                },
            }
            for area in range(3)
        }
    }
    tool = _tool(llm_api._build_tools(_mock_knx(project=project)), "knx__get_topology")

    result = (
        await tool.async_call(
            hass,
            llm.ToolInput(tool_name="knx__get_topology", tool_args={"limit": 5}),
            _llm_context(),
        )
    ).data

    # Three areas, twelve lines: a limit of 5 has to bite on the lines.
    assert len(result["lines"]) == 5
    assert result["total_count"] == 12
    assert result["next_offset"] == 5
    assert result["limit_reached"] is True
    # The area grouping survives the flattening.
    assert result["lines"][0]["area"] == "Area 0"


def _channel_project(devices: int = 2, channels: int = 3) -> dict[str, Any]:
    """A project of switch actuators: each channel has a switch and a status object."""
    project: dict[str, Any] = {"devices": {}, "communication_objects": {}}
    for device in range(1, devices + 1):
        address = f"1.1.{device}"
        device_channels = {}
        for channel in range(1, channels + 1):
            co_ids = []
            for number, (dpa, text) in enumerate(
                (("DPA-417-1", "Switch"), ("DPA-417-2", "Status"))
            ):
                co_id = f"{address}/O-{channel}{number}"
                co_ids.append(co_id)
                project["communication_objects"][co_id] = {
                    "name": text,
                    "number": channel * 10 + number,
                    "text": text,
                    "function_text": text,
                    "description": "",
                    "device_address": address,
                    "device_application": None,
                    "module": None,
                    "module_def": None,
                    "channel": f"CH-{channel}",
                    "dpts": [{"main": 1, "sub": 1}],
                    "dpas": [dpa],
                    "object_size": "1 Bit",
                    "group_address_links": [f"{device}/{channel}/{number}"],
                    "flags": {
                        "read": bool(number),
                        "write": not number,
                        "communication": True,
                        "transmit": bool(number),
                        "update": False,
                        "read_on_init": False,
                    },
                }
            device_channels[f"CH-{channel}"] = {
                "identifier": f"CH-{channel}",
                "name": f"Output {channel}",
                "functional_blocks": ["417"],
                "communication_object_ids": co_ids,
            }
        project["devices"][address] = {
            "individual_address": address,
            "channels": device_channels,
        }
    return project


async def _call(hass: HomeAssistant, project: dict, name: str, args: dict) -> Any:
    tool = _tool(llm_api._build_tools(_mock_knx(project=project)), name)
    return (
        await tool.async_call(
            hass, llm.ToolInput(tool_name=name, tool_args=args), _llm_context()
        )
    ).data


async def test_list_channels_tool_call(hass: HomeAssistant) -> None:
    """Channels are listed across devices and paginated by the library."""
    result = await _call(
        hass,
        _channel_project(),
        "knx__list_channels",
        {"functional_block": "417", "limit": 2},
    )

    assert result["total_count"] == 6
    assert result["next_offset"] == 2
    assert [
        (channel["device_address"], channel["identifier"])
        for channel in result["channels"]
    ] == [("1.1.1", "CH-1"), ("1.1.1", "CH-2")]


async def test_describe_channel_tool_call(hass: HomeAssistant) -> None:
    """A channel resolves to its communication objects and group addresses."""
    result = await _call(
        hass,
        _channel_project(),
        "knx__describe_channel",
        {"device_address": "1.1.2", "channel_identifier": "CH-3"},
    )

    assert result["found"] is True
    assert result["channel"]["name"] == "Output 3"
    assert result["group_addresses"] == ["2/3/0", "2/3/1"]
    assert [co["dpas"] for co in result["communication_objects"]] == [
        ["DPA-417-1"],
        ["DPA-417-2"],
    ]


async def test_describe_channel_unknown_channel(hass: HomeAssistant) -> None:
    """An unknown channel is reported as not found rather than raised."""
    result = await _call(
        hass,
        _channel_project(),
        "knx__describe_channel",
        {"device_address": "1.1.2", "channel_identifier": "CH-9"},
    )

    assert result["found"] is False
    assert result["communication_objects"] == []


def _space(
    identifier: str,
    space_type: str,
    name: str,
    *,
    devices: list[str] | None = None,
    functions: list[str] | None = None,
    spaces: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "type": space_type,
        "identifier": identifier,
        "name": name,
        "usage_id": None,
        "usage_text": "",
        "number": "",
        "description": "",
        "project_uid": None,
        "devices": devices or [],
        "functions": functions or [],
        "spaces": {space["name"]: space for space in spaces or []},
    }


def _space_project() -> dict[str, Any]:
    """A building with one floor of two rooms, each with a device and a function."""
    rooms = [
        _space("BP-3", "Room", "Kitchen", devices=["1.1.1"], functions=["F-1"]),
        _space("BP-4", "Room", "Office", devices=["1.1.2"], functions=["F-2"]),
    ]
    floor = _space("BP-2", "Floor", "Ground floor", spaces=rooms)
    building = _space("BP-1", "Building", "House", devices=["1.1.0"], spaces=[floor])
    return {
        "locations": {"House": building},
        "devices": {
            address: {
                "individual_address": address,
                "name": f"Device {address}",
                "hardware_name": "",
                "manufacturer_name": "",
                "order_number": "",
                "description": "",
                "communication_object_ids": [],
                "application": None,
                "channels": {},
                "space_id": space_id,
            }
            for address, space_id in (
                ("1.1.0", "BP-1"),
                ("1.1.1", "BP-3"),
                ("1.1.2", "BP-4"),
            )
        },
        "functions": {
            identifier: {
                "identifier": identifier,
                "name": f"Light {identifier}",
                "function_type": "FT-1",
                "space_id": space_id,
                "usage_text": "",
                "group_addresses": {},
            }
            for identifier, space_id in (("F-1", "BP-3"), ("F-2", "BP-4"))
        },
    }


@pytest.mark.parametrize(
    ("tool_args", "expected", "expected_total", "expected_next_offset"),
    [
        pytest.param({}, ["BP-1", "BP-2", "BP-3", "BP-4"], 4, None, id="all"),
        pytest.param({"limit": 3}, ["BP-1", "BP-2", "BP-3"], 4, 3, id="first_page"),
        pytest.param({"limit": 3, "offset": 3}, ["BP-4"], 4, None, id="last_page"),
        pytest.param({"type": "Room"}, ["BP-3", "BP-4"], 2, None, id="type"),
        pytest.param({"text": "office"}, ["BP-4"], 1, None, id="text"),
        pytest.param({"recursive": False}, ["BP-1"], 1, None, id="top_level"),
        pytest.param(
            {"parent_id": "BP-1", "recursive": False}, ["BP-2"], 1, None, id="children"
        ),
        pytest.param(
            {"parent_id": "BP-1"}, ["BP-2", "BP-3", "BP-4"], 3, None, id="subtree"
        ),
        pytest.param({"parent_id": "BP-9"}, [], 0, None, id="unknown_parent"),
    ],
)
async def test_list_spaces_tool_call(
    hass: HomeAssistant,
    tool_args: dict[str, Any],
    expected: list[str],
    expected_total: int,
    expected_next_offset: int | None,
) -> None:
    """Spaces are listed flat and paginated by the library."""
    result = await _call(hass, _space_project(), "knx__list_spaces", tool_args)

    assert [space["identifier"] for space in result["spaces"]] == expected
    assert result["total_count"] == expected_total
    assert result["next_offset"] == expected_next_offset


async def test_list_spaces_entry(hass: HomeAssistant) -> None:
    """A space names where it is and what is placed in it."""
    result = await _call(
        hass, _space_project(), "knx__list_spaces", {"text": "kitchen"}
    )

    assert result["spaces"] == [
        {
            "identifier": "BP-3",
            "type": "Room",
            "name": "Kitchen",
            "number": "",
            "description": "",
            "usage_text": "",
            "parent_id": "BP-2",
            "path": ["House", "Ground floor"],
            "devices": ["1.1.1"],
            "functions": ["F-1"],
            "child_count": 0,
        }
    ]


async def test_describe_space_tool_call(hass: HomeAssistant) -> None:
    """A space identifier resolves to its place in the building structure."""
    result = await _call(
        hass, _space_project(), "knx__describe_space", {"identifier": "BP-2"}
    )

    assert result["found"] is True
    assert result["space"]["name"] == "Ground floor"
    assert result["ancestors"] == [
        {"identifier": "BP-1", "type": "Building", "name": "House"}
    ]
    assert [child["name"] for child in result["children"]] == ["Kitchen", "Office"]


async def test_describe_space_unknown_space(hass: HomeAssistant) -> None:
    """An unknown space is reported as not found rather than raised."""
    result = await _call(
        hass, _space_project(), "knx__describe_space", {"identifier": "BP-9"}
    )

    assert result == {"found": False, "space": None, "ancestors": [], "children": []}


@pytest.mark.parametrize(
    ("tool_name", "key", "id_key", "tool_args", "expected"),
    [
        pytest.param(
            "knx__list_devices",
            "devices",
            "individual_address",
            {"space_id": "BP-3"},
            ["1.1.1"],
            id="devices_of_space",
        ),
        pytest.param(
            "knx__list_devices",
            "devices",
            "individual_address",
            {"space_id": "BP-2"},
            [],
            id="devices_of_floor_itself",
        ),
        pytest.param(
            "knx__list_devices",
            "devices",
            "individual_address",
            {"space_id": "BP-2", "include_subspaces": True},
            ["1.1.1", "1.1.2"],
            id="devices_below_floor",
        ),
        pytest.param(
            "knx__list_functions",
            "functions",
            "identifier",
            {"space_id": "BP-4"},
            ["F-2"],
            id="functions_of_space",
        ),
        pytest.param(
            "knx__list_functions",
            "functions",
            "identifier",
            {"space_id": "BP-1", "include_subspaces": True},
            ["F-1", "F-2"],
            id="functions_below_building",
        ),
    ],
)
async def test_devices_and_functions_filter_by_space(
    hass: HomeAssistant,
    tool_name: str,
    key: str,
    id_key: str,
    tool_args: dict[str, Any],
    expected: list[str],
) -> None:
    """Devices and functions are found by the space they are placed in."""
    result = await _call(hass, _space_project(), tool_name, tool_args)

    assert [item[id_key] for item in result[key]] == expected
    assert all(item["space_id"] is not None for item in result[key])


def test_describe_channel_requires_both_arguments() -> None:
    """A channel identifier is only unique within its device."""
    tool = _tool(llm_api._build_tools(_mock_knx()), "knx__describe_channel")
    with pytest.raises(probatio.Invalid):
        tool.parameters({"device_address": "1.1.1"})


async def test_find_similar_channels_is_paginated(hass: HomeAssistant) -> None:
    """Xknxproject returns every similar channel at once, aligned objects included.

    The aligned group objects are cut down to the channels of the page and the
    reference, so that a page does not carry the whole installation.
    """
    result = await _call(
        hass,
        _channel_project(devices=4),
        "knx__find_similar_channels",
        {"device_address": "1.1.1", "channel_identifier": "CH-1", "limit": 2},
    )

    assert result["found"] is True
    assert result["reference"]["identifier"] == "CH-1"
    # Four devices of three channels, less the reference itself.
    assert result["total_count"] == 11
    assert result["next_offset"] == 2
    assert result["limit_reached"] is True
    assert [
        (channel["device_address"], channel["identifier"])
        for channel in result["channels"]
    ] == [("1.1.1", "CH-2"), ("1.1.1", "CH-3")]
    assert [group["key"] for group in result["aligned_group_objects"]] == [
        "DPA-417-1",
        "DPA-417-2",
    ]
    assert [
        (entry["channel_identifier"], entry["group_addresses"])
        for entry in result["aligned_group_objects"][0]["entries"]
    ] == [("CH-1", ["1/1/0"]), ("CH-2", ["1/2/0"]), ("CH-3", ["1/3/0"])]


async def test_find_similar_channels_unknown_reference(hass: HomeAssistant) -> None:
    """An unknown reference channel is reported as not found rather than raised."""
    result = await _call(
        hass,
        _channel_project(),
        "knx__find_similar_channels",
        {"device_address": "9.9.9", "channel_identifier": "CH-1"},
    )

    assert result["found"] is False
    assert result["channels"] == []
    assert result["aligned_group_objects"] == []


def _suggestion(
    suggestion_id: str,
    platforms: list[str],
    address: str,
    space_id: str | None = None,
    device_classes: dict[str, str] | None = None,
) -> Any:
    """Build a suggestion as a provider would return it."""
    return ProviderSuggestion(
        id=suggestion_id,
        suggested_name=f"Suggested {suggestion_id}",
        group_id="1.1.1",
        group_name="Device",
        space_id=space_id,
        secondary_info="Channel",
        platform_options=platforms,
        suggestions={
            platform: PlatformSuggestion(
                knx={"ga_switch": {"write": address}, "sync_state": True},
                registry=SuggestedRegistryOptions(device_class=device_classes[platform])
                if device_classes and platform in device_classes
                else SuggestedRegistryOptions(),
                matched_group_addresses=[
                    SuggestedGroupAddress(address=address, name=f"GA {address}")
                ],
                unmatched=[],
            )
            for platform in platforms
        },
        metadata={},
    )


class _StubProvider(SuggestionProvider):
    """Provider returning a fixed set of suggestions."""

    provider_id = "stub"

    @override
    async def async_get_suggestions(
        self, hass: HomeAssistant, knx: Any
    ) -> ProviderResult:
        """Return three suggestions, the first one for two platforms."""
        return ProviderResult(
            suggestions=[
                _suggestion(
                    "a",
                    ["switch", "light"],
                    "1/2/3",
                    device_classes={"switch": "outlet"},
                ),
                _suggestion("b", ["switch"], "1/2/4"),
                _suggestion("c", ["switch"], "1/2/5"),
            ],
            hints={"state": "ok"},
        )


@pytest.fixture
def stub_suggestions() -> Any:
    """Replace the suggestion providers by one with known suggestions."""
    with patch(
        "homeassistant.components.knx.storage.entity_suggestions.SUGGESTION_PROVIDERS",
        [_StubProvider()],
    ):
        yield


async def _call_api(
    hass: HomeAssistant, admin_user: MockUser, name: str, args: dict[str, Any]
) -> Any:
    """Call a tool of the registered KNX API."""
    instance = await _api_instance(hass, admin_user)
    result = await instance.async_call_tool(
        llm.ToolInput(tool_name=name, tool_args=args)
    )
    return result.data


async def _state_read_started() -> None:
    """Let the initial state read of a new entity reach the outgoing queue.

    The state updater reads in a task of its own, which neither the tool call
    nor `async_block_till_done` waits for.
    """
    for _ in range(5):
        await asyncio.sleep(0)


@pytest.mark.usefixtures("stub_suggestions")
async def test_list_entity_suggestions(
    hass: HomeAssistant, knx: KNXTestKit, hass_admin_user: MockUser
) -> None:
    """Suggestions are paginated and leave out what is configured already."""
    await knx.setup_integration()

    result = await _call_api(
        hass, hass_admin_user, "knx__list_entity_suggestions", {"limit": 2}
    )
    assert [item["id"] for item in result["suggestions"]] == ["stub_a", "stub_b"]
    assert result["total_count"] == 3
    assert result["next_offset"] == 2
    assert result["providers"] == {"stub": {"state": "ok"}}

    result = await _call_api(
        hass, hass_admin_user, "knx__list_entity_suggestions", {"platform": "light"}
    )
    assert [item["id"] for item in result["suggestions"]] == ["stub_a"]

    assert (
        await _call_api(
            hass, hass_admin_user, "knx__create_entity", {"suggestion_id": "stub_b"}
        )
    )["success"]
    result = await _call_api(hass, hass_admin_user, "knx__list_entity_suggestions", {})
    assert [item["id"] for item in result["suggestions"]] == ["stub_a", "stub_c"]
    result = await _call_api(
        hass,
        hass_admin_user,
        "knx__list_entity_suggestions",
        {"include_configured": True},
    )
    assert result["total_count"] == 3
    assert result["suggestions"][1]["existing_entity_ids"] == ["switch.suggested_b"]


async def test_get_entity_schema(hass: HomeAssistant) -> None:
    """The options of a platform are described as the panel gets them."""
    tool = _tool(llm_api._build_tools(_mock_knx()), "knx__get_entity_schema")
    result = (
        await tool.async_call(
            hass,
            llm.ToolInput(tool_name=tool.name, tool_args={"platform": "switch"}),
            _llm_context(),
        )
    ).data

    ga_switch = next(
        option for option in result["knx"] if option["name"] == "ga_switch"
    )
    assert ga_switch["required"] is True
    assert ga_switch["options"]["write"] == {"required": True}
    assert [option["name"] for option in result["registry"]] == [
        "area",
        "device_class",
    ]
    json.dumps(result)  # must not raise

    with pytest.raises(probatio.Invalid):
        tool.parameters({"platform": "vacuum"})


@pytest.mark.parametrize("tool_name", ["knx__validate_entity", "knx__create_entity"])
async def test_invalid_entity_configuration_is_a_result(
    hass: HomeAssistant, knx: KNXTestKit, tool_name: str, hass_admin_user: MockUser
) -> None:
    """An invalid configuration tells what to correct instead of raising."""
    await knx.setup_integration()

    result = await _call_api(
        hass,
        hass_admin_user,
        tool_name,
        {
            "platform": "switch",
            "entity": {"name": "Test"},
            "knx": {"ga_switch": {"state": "1/2/3"}},
        },
    )

    assert result["success"] is False
    assert result["errors"][0]["path"][:3] == ["data", "knx", "ga_switch"]
    assert not hass.data[KNX_MODULE_KEY].config_store.get_entity_uids()


async def test_validate_entity_does_not_create(
    hass: HomeAssistant, knx: KNXTestKit, hass_admin_user: MockUser
) -> None:
    """A valid configuration is confirmed without creating the entity."""
    await knx.setup_integration()

    result = await _call_api(
        hass,
        hass_admin_user,
        "knx__validate_entity",
        {
            "platform": "switch",
            "entity": {"name": "Test"},
            "knx": {"ga_switch": {"write": "1/2/3"}},
        },
    )

    assert result == {"success": True, "entity_id": None}
    assert not hass.data[KNX_MODULE_KEY].config_store.get_entity_uids()


async def test_create_entity_from_configuration(
    hass: HomeAssistant,
    knx: KNXTestKit,
    entity_registry: er.EntityRegistry,
    hass_admin_user: MockUser,
) -> None:
    """An entity is created in a device made for it, and works on the bus."""
    await knx.setup_integration()

    device = await _call_api(
        hass, hass_admin_user, "knx__create_device", {"name": "Actuator"}
    )
    result = await _call_api(
        hass,
        hass_admin_user,
        "knx__create_entity",
        {
            "platform": "switch",
            "entity": {"name": "Socket", "device_info": device["device_info"]},
            "knx": {"ga_switch": {"write": "1/2/3", "state": "1/2/4"}},
        },
    )

    assert result == {"success": True, "entity_id": "switch.actuator_socket"}
    entry = entity_registry.async_get("switch.actuator_socket")
    assert entry is not None
    assert entry.device_id == device["device_id"]
    await _state_read_started()
    await knx.assert_read("1/2/4", response=True)
    assert hass.states.get("switch.actuator_socket").state == STATE_ON
    # the entity is stored, so it is there again after a restart
    assert (
        hass.data[KNX_MODULE_KEY].config_store.get_entity_config(
            "switch.actuator_socket"
        )["data"]["knx"]["ga_switch"]["write"]
        == "1/2/3"
    )


async def test_create_entity_registry_options(
    hass: HomeAssistant,
    knx: KNXTestKit,
    hass_admin_user: MockUser,
    area_registry: ar.AreaRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Registry options are validated, and applied to the new entity."""
    await knx.setup_integration()
    area = area_registry.async_create("Kitchen")
    config = {
        "platform": "switch",
        "entity": {"name": "Socket"},
        "knx": {"ga_switch": {"write": "1/2/3"}},
    }

    result = await _call_api(
        hass,
        hass_admin_user,
        "knx__validate_entity",
        config | {"registry": {"area": {"area_id": "unknown"}}},
    )
    assert result["success"] is False
    assert result["errors"][0]["path"] == ["data", "registry", "area", "area_id"]

    result = await _call_api(
        hass,
        hass_admin_user,
        "knx__create_entity",
        config | {"registry": {"area": {"area_id": area.id}, "device_class": "outlet"}},
    )
    assert result == {"success": True, "entity_id": "switch.kitchen_socket"}
    entry = entity_registry.async_get("switch.kitchen_socket")
    assert entry.area_id == area.id
    assert entry.device_class == "outlet"


@pytest.mark.usefixtures("stub_suggestions")
async def test_create_entity_from_suggestion(
    hass: HomeAssistant, knx: KNXTestKit, hass_admin_user: MockUser
) -> None:
    """A suggestion is all it takes; arguments next to it adjust it."""
    await knx.setup_integration()
    config_store = hass.data[KNX_MODULE_KEY].config_store

    result = await _call_api(
        hass, hass_admin_user, "knx__create_entity", {"suggestion_id": "stub_a"}
    )
    # the first platform option and the suggested name are the defaults
    assert result == {"success": True, "entity_id": "switch.suggested_a"}

    result = await _call_api(
        hass,
        hass_admin_user,
        "knx__create_entity",
        {
            "suggestion_id": "stub_a",
            "platform": "light",
            "entity": {"name": "Ceiling"},
            "knx": {"ga_switch": {"write": "1/2/3", "state": "1/2/9"}},
        },
    )
    assert result == {"success": True, "entity_id": "light.ceiling"}
    await _state_read_started()
    await knx.assert_read("1/2/9", response=True)
    assert config_store.get_entity_config("light.ceiling")["data"]["knx"][
        "ga_switch"
    ] == {"write": "1/2/3", "state": "1/2/9", "passive": []}


@pytest.mark.parametrize(
    ("arguments", "entity_id", "device_class"),
    [
        pytest.param({}, "switch.suggested_a", "outlet", id="suggested"),
        pytest.param(
            {"registry": {"device_class": "switch"}},
            "switch.suggested_a",
            "switch",
            id="given_replaces_suggested",
        ),
        # it was suggested for the address that is replaced
        pytest.param(
            {"knx": {"ga_switch": {"write": "1/2/9"}}},
            "switch.suggested_a",
            None,
            id="suggested_address_replaced",
        ),
        pytest.param(
            {"knx": {"ga_switch": {"write": "1/2/3"}}},
            "switch.suggested_a",
            "outlet",
            id="suggested_address_given_again",
        ),
        pytest.param(
            {"knx": {"sync_state": "init"}},
            "switch.suggested_a",
            "outlet",
            id="other_suggested_option_replaced",
        ),
        # the device class is suggested for the switch, a light has none
        pytest.param(
            {"platform": "light"}, "light.suggested_a", None, id="other_platform"
        ),
    ],
)
@pytest.mark.usefixtures("stub_suggestions")
async def test_create_entity_with_suggested_device_class(
    hass: HomeAssistant,
    knx: KNXTestKit,
    hass_admin_user: MockUser,
    entity_registry: er.EntityRegistry,
    arguments: dict[str, Any],
    entity_id: str,
    device_class: str | None,
) -> None:
    """An entity from a suggestion gets its device class unless one is given."""
    await knx.setup_integration()
    config = {"suggestion_id": "stub_a"} | arguments

    result = await _call_api(hass, hass_admin_user, "knx__validate_entity", config)
    assert result == {"success": True, "entity_id": None}

    result = await _call_api(hass, hass_admin_user, "knx__create_entity", config)
    assert result == {"success": True, "entity_id": entity_id}
    entry = entity_registry.async_get(entity_id)
    assert entry is not None
    assert entry.device_class == device_class


async def test_create_entity_in_suggested_area(
    hass: HomeAssistant,
    knx: KNXTestKit,
    hass_admin_user: MockUser,
    hass_storage: dict[str, Any],
    area_registry: ar.AreaRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """An entity from a suggestion is created in its suggested area."""
    hass_storage[KNX_PROJECT_STORAGE_KEY] = {
        "version": 1,
        "data": {
            "info": {
                "xknxproject_version": "3.11.1",
                "group_address_style": "ThreeLevel",
            },
            "group_addresses": {},
            "devices": {},
            "communication_objects": {},
            "locations": {
                "R-1": {
                    "type": "Room",
                    "identifier": "R-1",
                    "name": "Kitchen",
                    "spaces": {},
                }
            },
        },
    }
    await knx.setup_integration()

    class _AreaProvider(_StubProvider):
        @override
        async def async_get_suggestions(
            self, hass: HomeAssistant, knx: Any
        ) -> ProviderResult:
            return ProviderResult(
                suggestions=[_suggestion("d", ["switch"], "1/2/6", "R-1")],
                hints={"state": "ok"},
            )

    with patch(
        "homeassistant.components.knx.storage.entity_suggestions.SUGGESTION_PROVIDERS",
        [_AreaProvider()],
    ):
        result = await _call_api(
            hass, hass_admin_user, "knx__create_entity", {"suggestion_id": "stub_d"}
        )
        assert result == {"success": True, "entity_id": "switch.kitchen_suggested_d"}
        entity = entity_registry.async_get("switch.kitchen_suggested_d")
        # the area is created if missing
        assert area_registry.async_get_area(entity.area_id).name == "Kitchen"

        # an entity of a device takes the area of its device
        device = await _call_api(
            hass, hass_admin_user, "knx__create_device", {"name": "Actuator"}
        )
        result = await _call_api(
            hass,
            hass_admin_user,
            "knx__create_entity",
            {
                "suggestion_id": "stub_d",
                "entity": {"name": "Socket", "device_info": device["device_info"]},
            },
        )
    assert result == {"success": True, "entity_id": "switch.actuator_socket"}
    assert entity_registry.async_get("switch.actuator_socket").area_id is None


@pytest.mark.usefixtures("stub_suggestions")
@pytest.mark.parametrize(
    ("args", "error"),
    [
        pytest.param({"suggestion_id": "stub_x"}, "suggestion not found", id="unknown"),
        pytest.param(
            {"suggestion_id": "stub_b", "platform": "light"},
            "not available for light",
            id="platform_not_offered",
        ),
        pytest.param({"entity": {"name": "Test"}}, "is required", id="no_platform"),
    ],
)
async def test_create_entity_argument_errors(
    hass: HomeAssistant,
    knx: KNXTestKit,
    args: dict[str, Any],
    error: str,
    hass_admin_user: MockUser,
) -> None:
    """Arguments that can not be resolved to a configuration are tool errors."""
    await knx.setup_integration()

    with pytest.raises(HomeAssistantError, match=error) as err:
        await _call_api(hass, hass_admin_user, "knx__create_entity", args)
    assert err.value.translation_key == "llm_tool_failed"


async def test_create_device(
    hass: HomeAssistant,
    knx: KNXTestKit,
    area_registry: ar.AreaRegistry,
    device_registry: dr.DeviceRegistry,
    hass_admin_user: MockUser,
) -> None:
    """A device is created in an area and reports how entities refer to it."""
    await knx.setup_integration()
    area = area_registry.async_create("Kitchen")

    result = await _call_api(
        hass,
        hass_admin_user,
        "knx__create_device",
        {"name": "Actuator", "area_id": area.id},
    )

    device = device_registry.async_get(result["device_id"])
    assert device is not None
    assert device.name == "Actuator"
    assert device.area_id == area.id
    assert device.identifiers == {(DOMAIN, result["device_info"])}
    assert result["area_id"] == area.id

    with pytest.raises(HomeAssistantError, match="Area garage not found"):
        await _call_api(
            hass,
            hass_admin_user,
            "knx__create_device",
            {"name": "Other", "area_id": "garage"},
        )


async def _create_switch(
    hass: HomeAssistant,
    hass_admin_user: MockUser,
    name: str,
    write: str,
    device_info: str | None = None,
) -> str:
    """Create a switch and return its entity id."""
    result = await _call_api(
        hass,
        hass_admin_user,
        "knx__create_entity",
        {
            "platform": "switch",
            "entity": {"name": name, "device_info": device_info},
            "knx": {"ga_switch": {"write": write}},
        },
    )
    assert result["success"] is True
    return result["entity_id"]


async def test_list_entities(
    hass: HomeAssistant, knx: KNXTestKit, hass_admin_user: MockUser
) -> None:
    """Entities are listed with their group addresses, filtered and paginated."""
    await knx.setup_integration()
    device = await _call_api(
        hass, hass_admin_user, "knx__create_device", {"name": "Actuator"}
    )
    await _create_switch(hass, hass_admin_user, "B", "1/2/4", device["device_info"])
    await _create_switch(hass, hass_admin_user, "A", "1/2/3")

    result = await _call_api(hass, hass_admin_user, "knx__list_entities", {})
    assert result["total_count"] == 2
    assert result["entities"] == [
        {
            "entity_id": "switch.a",
            "platform": "switch",
            "name": "A",
            "device_id": None,
            "disabled": False,
            "group_addresses": ["1/2/3"],
        },
        {
            "entity_id": "switch.actuator_b",
            "platform": "switch",
            "name": "B",
            "device_id": device["device_id"],
            "disabled": False,
            "group_addresses": ["1/2/4"],
        },
    ]

    result = await _call_api(hass, hass_admin_user, "knx__list_entities", {"limit": 1})
    assert [entity["entity_id"] for entity in result["entities"]] == ["switch.a"]
    assert result["next_offset"] == 1

    result = await _call_api(
        hass, hass_admin_user, "knx__list_entities", {"platform": "light"}
    )
    assert result["entities"] == []


async def test_update_entity(
    hass: HomeAssistant, knx: KNXTestKit, hass_admin_user: MockUser
) -> None:
    """The configuration read back can be changed and written again."""
    await knx.setup_integration()
    entity_id = await _create_switch(hass, hass_admin_user, "Socket", "1/2/3")

    config = await _call_api(
        hass, hass_admin_user, "knx__get_entity_config", {"entity_id": entity_id}
    )
    assert config["platform"] == "switch"
    assert config["data"]["entity"]["name"] == "Socket"
    assert config["data"]["knx"]["ga_switch"]["write"] == "1/2/3"

    config["data"]["knx"]["ga_switch"]["write"] = "1/2/9"
    result = await _call_api(
        hass,
        hass_admin_user,
        "knx__update_entity",
        {"entity_id": entity_id, **config["data"]},
    )
    assert result == {"success": True, "entity_id": entity_id}

    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": entity_id}, blocking=True
    )
    await knx.assert_write("1/2/9", True)
    config = await _call_api(
        hass, hass_admin_user, "knx__get_entity_config", {"entity_id": entity_id}
    )
    assert config["data"]["knx"]["ga_switch"]["write"] == "1/2/9"


async def test_update_entity_invalid_configuration_is_a_result(
    hass: HomeAssistant, knx: KNXTestKit, hass_admin_user: MockUser
) -> None:
    """An invalid configuration tells what to correct and changes nothing."""
    await knx.setup_integration()
    entity_id = await _create_switch(hass, hass_admin_user, "Socket", "1/2/3")

    result = await _call_api(
        hass,
        hass_admin_user,
        "knx__update_entity",
        {"entity_id": entity_id, "entity": {"name": "Socket"}, "knx": {}},
    )

    assert result["success"] is False
    assert result["errors"][0]["path"][:3] == ["data", "knx", "ga_switch"]
    config = await _call_api(
        hass, hass_admin_user, "knx__get_entity_config", {"entity_id": entity_id}
    )
    assert config["data"]["knx"]["ga_switch"]["write"] == "1/2/3"


async def test_delete_entity(
    hass: HomeAssistant,
    knx: KNXTestKit,
    entity_registry: er.EntityRegistry,
    hass_admin_user: MockUser,
) -> None:
    """An entity is removed with its configuration."""
    await knx.setup_integration()
    entity_id = await _create_switch(hass, hass_admin_user, "Socket", "1/2/3")

    assert await _call_api(
        hass, hass_admin_user, "knx__delete_entity", {"entity_id": entity_id}
    ) == {"success": True}

    assert entity_registry.async_get(entity_id) is None
    assert not hass.data[KNX_MODULE_KEY].config_store.get_entity_uids()


@pytest.mark.parametrize(
    ("tool_name", "args"),
    [
        pytest.param("knx__get_entity_config", {}, id="get_entity_config"),
        pytest.param("knx__delete_entity", {}, id="delete_entity"),
        pytest.param(
            "knx__update_entity", {"entity": {}, "knx": {}}, id="update_entity"
        ),
    ],
)
async def test_unknown_entity_is_a_tool_error(
    hass: HomeAssistant,
    knx: KNXTestKit,
    tool_name: str,
    args: dict[str, Any],
    hass_admin_user: MockUser,
) -> None:
    """An entity that is not a KNX UI entity is reported as a tool error."""
    await knx.setup_integration()

    with pytest.raises(HomeAssistantError, match="Entity not found") as err:
        await _call_api(
            hass, hass_admin_user, tool_name, {"entity_id": "switch.unknown", **args}
        )
    assert err.value.translation_key == "llm_tool_failed"


async def test_delete_device(
    hass: HomeAssistant,
    knx: KNXTestKit,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    hass_admin_user: MockUser,
) -> None:
    """A device is removed together with its entities; others stay."""
    await knx.setup_integration()
    device = await _call_api(
        hass, hass_admin_user, "knx__create_device", {"name": "Actuator"}
    )
    in_device = await _create_switch(
        hass, hass_admin_user, "A", "1/2/3", device["device_info"]
    )
    standalone = await _create_switch(hass, hass_admin_user, "B", "1/2/4")

    assert await _call_api(
        hass, hass_admin_user, "knx__delete_device", {"device_id": device["device_id"]}
    ) == {"success": True}

    assert device_registry.async_get(device["device_id"]) is None
    assert entity_registry.async_get(in_device) is None
    assert entity_registry.async_get(standalone) is not None


async def test_delete_device_refuses_other_devices(
    hass: HomeAssistant,
    knx: KNXTestKit,
    device_registry: dr.DeviceRegistry,
    hass_admin_user: MockUser,
) -> None:
    """The interface device and devices of other integrations are left alone."""
    await knx.setup_integration()
    interface = hass.data[KNX_MODULE_KEY].interface_device.device

    with pytest.raises(HomeAssistantError, match="can not be removed"):
        await _call_api(
            hass, hass_admin_user, "knx__delete_device", {"device_id": interface.id}
        )
    with pytest.raises(HomeAssistantError, match="KNX device not found"):
        await _call_api(
            hass, hass_admin_user, "knx__delete_device", {"device_id": "unknown"}
        )
    assert device_registry.async_get(interface.id) is not None


async def test_list_group_address_usage(
    hass: HomeAssistant,
    knx: KNXTestKit,
    entity_registry: er.EntityRegistry,
    hass_admin_user: MockUser,
) -> None:
    """Used addresses are listed with their entities, UI and YAML."""
    await knx.setup_integration(
        {SwitchSchema.PLATFORM: {CONF_NAME: "yaml", KNX_ADDRESS: "1/2/3"}}
    )
    await _create_switch(hass, hass_admin_user, "A", "1/2/3")
    await _create_switch(hass, hass_admin_user, "B", "1/2/10")
    entity_registry.async_update_entity(
        "switch.b", disabled_by=er.RegistryEntryDisabler.USER
    )
    await hass.async_block_till_done()

    result = await _call_api(hass, hass_admin_user, "knx__list_group_address_usage", {})
    assert result["group_addresses"] == [
        {
            "address": "1/2/3",
            "name": None,
            "entities": [
                {
                    "entity_id": "switch.a",
                    "platform": "switch",
                    "ui": True,
                    "disabled": False,
                },
                {
                    "entity_id": "switch.yaml",
                    "platform": "switch",
                    "ui": False,
                    "disabled": False,
                },
            ],
            "exposes": [],
        },
        {
            "address": "1/2/10",
            "name": None,
            "entities": [
                {
                    "entity_id": "switch.b",
                    "platform": "switch",
                    "ui": True,
                    "disabled": True,
                }
            ],
            "exposes": [],
        },
    ]

    result = await _call_api(
        hass,
        hass_admin_user,
        "knx__list_group_address_usage",
        {"group_addresses": ["9/7/9", "1/2/10"], "limit": 1},
    )
    assert result["total_count"] == 2
    assert result["next_offset"] == 1
    assert result["group_addresses"] == [
        {
            "address": "1/2/10",
            "name": None,
            "entities": [
                {
                    "entity_id": "switch.b",
                    "platform": "switch",
                    "ui": True,
                    "disabled": True,
                }
            ],
            "exposes": [],
        }
    ]

    result = await _call_api(
        hass,
        hass_admin_user,
        "knx__list_group_address_usage",
        {"group_addresses": ["9/7/9"]},
    )
    assert result["group_addresses"] == [
        {"address": "9/7/9", "name": None, "entities": [], "exposes": []}
    ]


@pytest.mark.usefixtures("load_knxproj")
async def test_list_group_address_usage_names_project_addresses(
    hass: HomeAssistant, knx: KNXTestKit, hass_admin_user: MockUser
) -> None:
    """With a project loaded, addresses carry their name from the project."""
    await knx.setup_integration()
    await _create_switch(hass, hass_admin_user, "A", "0/0/1")
    await _create_switch(hass, hass_admin_user, "B", "9/7/9")

    result = await _call_api(hass, hass_admin_user, "knx__list_group_address_usage", {})
    assert [
        (ga["address"], ga["name"], [entity["entity_id"] for entity in ga["entities"]])
        for ga in result["group_addresses"]
    ] == [("0/0/1", "Binary", ["switch.a"]), ("9/7/9", None, ["switch.b"])]


async def test_project_group_addresses_name_their_entities(
    hass: HomeAssistant,
    knx: KNXTestKit,
    hass_admin_user: MockUser,
    hass_storage: dict[str, Any],
    current_project_data: dict[str, Any],
) -> None:
    """The group addresses of the project carry the entities using them."""
    hass_storage[KNX_PROJECT_STORAGE_KEY] = {"version": 1, "data": current_project_data}
    await knx.setup_integration()
    await _create_switch(hass, hass_admin_user, "B", "1/0/0")
    await _create_switch(hass, hass_admin_user, "A", "1/0/0")

    result = await _call_api(hass, hass_admin_user, "knx__list_group_addresses", {})
    assert result["total_count"] == 19
    assert {
        ga["address"]: ga["entity_ids"]
        for ga in result["group_addresses"]
        if ga["entity_ids"]
    } == {"1/0/0": ["switch.a", "switch.b"]}

    result = await _call_api(
        hass, hass_admin_user, "knx__describe_group_address", {"address": "1/0/0"}
    )
    assert result["group_address"]["entity_ids"] == ["switch.a", "switch.b"]

    result = await _call_api(
        hass, hass_admin_user, "knx__describe_group_address", {"address": "9/7/9"}
    )
    assert result["found"] is False
    assert result["group_address"] is None

    result = await _call_api(
        hass, hass_admin_user, "knx__list_group_addresses", {"text": "matches nothing"}
    )
    assert result["group_addresses"] == []
    assert result["total_count"] == 0


async def test_group_address_usage_includes_exposes(
    hass: HomeAssistant,
    knx: KNXTestKit,
    hass_admin_user: MockUser,
    hass_storage: dict[str, Any],
    current_project_data: dict[str, Any],
) -> None:
    """Entities exposed to a group address are named, UI and YAML exposes alike."""
    hass_storage[KNX_PROJECT_STORAGE_KEY] = {"version": 1, "data": current_project_data}
    await knx.setup_integration(
        {
            CONF_KNX_EXPOSE: [
                {
                    CONF_TYPE: "percent",
                    KNX_ADDRESS: "1/0/0",
                    CONF_ENTITY_ID: "cover.test",
                    CONF_ATTRIBUTE: "current_tilt_position",
                },
                {
                    CONF_TYPE: "temperature",
                    KNX_ADDRESS: "1/0/0",
                    CONF_ENTITY_ID: "sensor.yaml_only",
                },
            ]
        },
        config_store_fixture="config_store_expose.json",
    )
    await _create_switch(hass, hass_admin_user, "A", "2/2/2")

    result = await _call_api(hass, hass_admin_user, "knx__list_group_address_usage", {})
    assert [
        (ga["address"], ga["name"], ga["entities"], ga["exposes"])
        for ga in result["group_addresses"]
    ] == [
        (
            "1/0/0",
            "Test",
            [],
            [
                {"entity_id": "cover.test", "ui": False},
                {"entity_id": "sensor.yaml_only", "ui": False},
            ],
        ),
        ("1/1/1", None, [], [{"entity_id": "cover.test", "ui": True}]),
        (
            "2/2/2",
            None,
            [
                {
                    "entity_id": "switch.a",
                    "platform": "switch",
                    "ui": True,
                    "disabled": False,
                }
            ],
            [{"entity_id": "cover.test", "ui": True}],
        ),
    ]

    result = await _call_api(
        hass, hass_admin_user, "knx__list_group_addresses", {"text": "1/0/0"}
    )
    assert [
        (ga["address"], ga["entity_ids"], ga["exposed_entity_ids"])
        for ga in result["group_addresses"]
    ] == [("1/0/0", [], ["cover.test", "sensor.yaml_only"])]

    result = await _call_api(
        hass, hass_admin_user, "knx__describe_group_address", {"address": "1/0/0"}
    )
    assert result["group_address"]["exposed_entity_ids"] == [
        "cover.test",
        "sensor.yaml_only",
    ]


_YAML_EXPOSES = {
    CONF_KNX_EXPOSE: [
        {
            CONF_TYPE: "percent",
            KNX_ADDRESS: "1/0/0",
            CONF_ENTITY_ID: "cover.test",
            CONF_ATTRIBUTE: "current_tilt_position",
        },
        {
            CONF_TYPE: "temperature",
            KNX_ADDRESS: "1/0/1",
            CONF_ENTITY_ID: "sensor.yaml_only",
        },
    ]
}


async def test_list_exposes(
    hass: HomeAssistant, knx: KNXTestKit, hass_admin_user: MockUser
) -> None:
    """Exposed entities are listed with their addresses, UI and YAML told apart."""
    await knx.setup_integration(
        _YAML_EXPOSES, config_store_fixture="config_store_expose.json"
    )

    result = await _call_api(hass, hass_admin_user, "knx__list_exposes", {})
    assert result == {
        "exposes": [
            {
                "entity_id": "cover.test",
                "group_addresses": [
                    {"address": "1/1/1", "ui": True},
                    {"address": "2/2/2", "ui": True},
                    {"address": "1/0/0", "ui": False},
                ],
            },
            {
                "entity_id": "sensor.yaml_only",
                "group_addresses": [{"address": "1/0/1", "ui": False}],
            },
        ],
        "total_count": 2,
        "offset": 0,
        "next_offset": None,
        "limit_reached": False,
    }

    result = await _call_api(
        hass, hass_admin_user, "knx__list_exposes", {"limit": 1, "offset": 1}
    )
    assert [expose["entity_id"] for expose in result["exposes"]] == ["sensor.yaml_only"]
    assert result["total_count"] == 2
    assert result["limit_reached"] is False

    result = await _call_api(hass, hass_admin_user, "knx__list_exposes", {"limit": 1})
    assert [expose["entity_id"] for expose in result["exposes"]] == ["cover.test"]
    assert result["next_offset"] == 1


async def test_get_expose_config(
    hass: HomeAssistant, knx: KNXTestKit, hass_admin_user: MockUser
) -> None:
    """The stored configuration is returned in the form knx__update_expose takes."""
    await knx.setup_integration(config_store_fixture="config_store_expose.json")

    config = await _call_api(
        hass, hass_admin_user, "knx__get_expose_config", {"entity_id": "cover.test"}
    )
    assert config == {
        "entity_id": "cover.test",
        "options": [
            {"ga": {"write": "1/1/1", "dpt": "1.001"}},
            {
                "ga": {"write": "2/2/2", "dpt": "5.001"},
                "attribute": "current_position",
                "value_template": "{{ 100 - value }}",
                "cooldown": 5.0,
            },
        ],
        "notes": "Invert cover position for KNX uses 0: open",
    }
    assert await _call_api(hass, hass_admin_user, "knx__validate_expose", config) == {
        "success": True,
        "entity_id": "cover.test",
    }


async def test_expose_round_trip(
    hass: HomeAssistant,
    knx: KNXTestKit,
    hass_admin_user: MockUser,
    hass_storage: dict[str, Any],
) -> None:
    """An expose is created, read, changed and deleted, and sends while it exists."""
    await knx.setup_integration()
    entity_id = "sensor.outdoor"
    hass.states.async_set(entity_id, "20")
    stored = hass.data[KNX_MODULE_KEY].config_store.data["expose"]

    result = await _call_api(
        hass,
        hass_admin_user,
        "knx__update_expose",
        {
            "entity_id": entity_id,
            "options": [{"ga": {"write": "1/2/3", "dpt": "9.001"}}],
            "notes": "Outdoor temperature",
        },
    )
    assert result == {"success": True, "entity_id": entity_id}
    await hass.async_block_till_done()
    # the state at creation initializes the expose without sending
    await knx.assert_no_telegram()
    assert stored == {
        entity_id: {
            "options": [{"ga": {"write": "1/2/3", "dpt": "9.001"}}],
            "notes": "Outdoor temperature",
        }
    }
    assert hass_storage["knx/config_store.json"]["data"]["expose"] == stored

    hass.states.async_set(entity_id, "21.5")
    await hass.async_block_till_done()
    await knx.assert_write("1/2/3", (0x0C, 0x33))

    result = await _call_api(hass, hass_admin_user, "knx__list_exposes", {})
    assert result["exposes"] == [
        {"entity_id": entity_id, "group_addresses": [{"address": "1/2/3", "ui": True}]}
    ]

    config = await _call_api(
        hass, hass_admin_user, "knx__get_expose_config", {"entity_id": entity_id}
    )
    assert config == {"entity_id": entity_id, **stored[entity_id]}

    config["options"][0]["ga"]["write"] = "1/2/9"
    config["options"].append(
        {
            "ga": {"write": "1/2/10", "dpt": "5.001"},
            "attribute": "battery",
            "send_on_init": True,
        }
    )
    hass.states.async_set(entity_id, "21.5", {"battery": 100})
    await hass.async_block_till_done()
    await knx.assert_no_telegram()
    assert await _call_api(hass, hass_admin_user, "knx__update_expose", config) == {
        "success": True,
        "entity_id": entity_id,
    }
    await hass.async_block_till_done()
    await knx.assert_write("1/2/10", (0xFF,))
    assert [option["ga"]["write"] for option in stored[entity_id]["options"]] == [
        "1/2/9",
        "1/2/10",
    ]
    assert stored[entity_id]["options"][1]["send_on_init"] is True

    hass.states.async_set(entity_id, "22", {"battery": 100})
    await hass.async_block_till_done()
    await knx.assert_write("1/2/9", (0x0C, 0x4C))

    assert await _call_api(
        hass, hass_admin_user, "knx__delete_expose", {"entity_id": entity_id}
    ) == {"success": True}
    assert stored == {}
    assert hass_storage["knx/config_store.json"]["data"]["expose"] == {}
    hass.states.async_set(entity_id, "23", {"battery": 50})
    await hass.async_block_till_done()
    await knx.assert_no_telegram()
    result = await _call_api(hass, hass_admin_user, "knx__list_exposes", {})
    assert result["exposes"] == []


@pytest.mark.parametrize("tool_name", ["knx__validate_expose", "knx__update_expose"])
@pytest.mark.parametrize(
    ("option", "path"),
    [
        pytest.param(
            {"ga": {"write": "1/2/3"}},
            ["data", "options", "0", "ga", "dpt"],
            id="missing_dpt",
        ),
        pytest.param(
            {"ga": {"write": "1/2/3", "dpt": "9.001"}, "value_template": "static"},
            ["data", "options", "0", "value_template"],
            id="static_template",
        ),
        pytest.param(
            {"ga": {"write": "1/2/3", "dpt": "9.001"}, "cooldown": -1},
            ["data", "options", "0", "cooldown"],
            id="negative_cooldown",
        ),
    ],
)
async def test_invalid_expose_configuration_is_a_result(
    hass: HomeAssistant,
    knx: KNXTestKit,
    tool_name: str,
    option: dict[str, Any],
    path: list[str],
    hass_admin_user: MockUser,
) -> None:
    """An invalid configuration tells what to correct instead of raising."""
    await knx.setup_integration()

    result = await _call_api(
        hass,
        hass_admin_user,
        tool_name,
        {"entity_id": "sensor.outdoor", "options": [option]},
    )

    assert result["success"] is False
    assert result["errors"][0]["path"] == path
    assert hass.data[KNX_MODULE_KEY].config_store.data["expose"] == {}


async def test_validate_expose_does_not_store(
    hass: HomeAssistant, knx: KNXTestKit, hass_admin_user: MockUser
) -> None:
    """A valid configuration is confirmed without exposing anything."""
    await knx.setup_integration()

    result = await _call_api(
        hass,
        hass_admin_user,
        "knx__validate_expose",
        {
            "entity_id": "sensor.outdoor",
            "options": [
                {"ga": {"write": "1/2/3", "dpt": "9.001"}, "send_on_init": True}
            ],
        },
    )

    assert result == {"success": True, "entity_id": "sensor.outdoor"}
    assert hass.data[KNX_MODULE_KEY].config_store.data["expose"] == {}
    hass.states.async_set("sensor.outdoor", "20")
    await hass.async_block_till_done()
    await knx.assert_no_telegram()


def test_expose_requires_an_option() -> None:
    """An expose without options is what knx__delete_expose is for."""
    tool = _tool(llm_api._build_tools(_mock_knx()), "knx__update_expose")
    with pytest.raises(probatio.Invalid):
        tool.parameters({"entity_id": "sensor.outdoor", "options": []})


@pytest.mark.parametrize(
    ("tool_name", "args", "error"),
    [
        pytest.param(
            "knx__get_expose_config",
            {"entity_id": "sensor.yaml_only"},
            "configured in YAML",
            id="get_yaml",
        ),
        pytest.param(
            "knx__delete_expose",
            {"entity_id": "sensor.yaml_only"},
            "configured in YAML",
            id="delete_yaml",
        ),
        pytest.param(
            "knx__update_expose",
            {
                "entity_id": "sensor.yaml_only",
                "options": [{"ga": {"write": "1/0/1", "dpt": "9.001"}}],
            },
            "exposed to 1/0/1 in YAML",
            id="update_yaml",
        ),
        pytest.param(
            "knx__validate_expose",
            {
                "entity_id": "cover.test",
                "options": [
                    {"ga": {"write": "1/1/1", "dpt": "1.001"}},
                    {"ga": {"write": "1/0/0", "dpt": "5.001"}},
                ],
            },
            "exposed to 1/0/0 in YAML",
            id="validate_yaml",
        ),
        pytest.param(
            "knx__get_expose_config",
            {"entity_id": "sensor.unknown"},
            "Entity not found in expose configuration",
            id="get_unknown",
        ),
        pytest.param(
            "knx__delete_expose",
            {"entity_id": "sensor.unknown"},
            "Entity not found in expose configuration",
            id="delete_unknown",
        ),
    ],
)
async def test_yaml_and_unknown_exposes_are_tool_errors(
    hass: HomeAssistant,
    knx: KNXTestKit,
    tool_name: str,
    args: dict[str, Any],
    error: str,
    hass_admin_user: MockUser,
) -> None:
    """An expose configured in YAML is not read, replaced or deleted."""
    await knx.setup_integration(
        _YAML_EXPOSES, config_store_fixture="config_store_expose.json"
    )
    config_store = hass.data[KNX_MODULE_KEY].config_store
    stored = json.loads(json.dumps(config_store.data["expose"]))

    with pytest.raises(HomeAssistantError, match=error) as err:
        await _call_api(hass, hass_admin_user, tool_name, args)

    assert err.value.translation_key == "llm_tool_failed"
    assert config_store.data["expose"] == stored


async def test_expose_next_to_yaml_expose(
    hass: HomeAssistant, knx: KNXTestKit, hass_admin_user: MockUser
) -> None:
    """An entity exposed in YAML can be exposed to another address."""
    await knx.setup_integration(_YAML_EXPOSES)

    result = await _call_api(
        hass,
        hass_admin_user,
        "knx__update_expose",
        {
            "entity_id": "sensor.yaml_only",
            "options": [{"ga": {"write": "1/0/9", "dpt": "9.001"}}],
        },
    )

    assert result == {"success": True, "entity_id": "sensor.yaml_only"}
    result = await _call_api(hass, hass_admin_user, "knx__list_exposes", {})
    assert result["exposes"][1] == {
        "entity_id": "sensor.yaml_only",
        "group_addresses": [
            {"address": "1/0/9", "ui": True},
            {"address": "1/0/1", "ui": False},
        ],
    }


def _addressed_channel_project() -> dict[str, Any]:
    """The channel project with its group addresses, and one central address."""
    project = _channel_project(devices=2, channels=12)
    group_addresses: dict[str, Any] = {}
    for co_id, communication_object in project["communication_objects"].items():
        if communication_object["number"] % 10 == 0:
            communication_object["group_address_links"].append("0/0/1")
        for address in communication_object["group_address_links"]:
            group_addresses.setdefault(
                address,
                {
                    "address": address,
                    "name": f"GA {address}",
                    "dpt": {"main": 1, "sub": 1},
                    "communication_object_ids": [],
                },
            )["communication_object_ids"].append(co_id)
    for address, device in project["devices"].items():
        device["name"] = f"Actuator {address}"
    return project | {"group_addresses": group_addresses}


async def test_describe_entity_group_addresses(
    hass: HomeAssistant, knx: KNXTestKit, hass_admin_user: MockUser
) -> None:
    """Addresses resolve to their channels; the one on another channel stands out."""
    await knx.setup_integration()
    result = await _call_api(
        hass,
        hass_admin_user,
        "knx__create_entity",
        {
            "platform": "switch",
            "entity": {"name": "A"},
            "knx": {
                "ga_switch": {
                    "write": "1/1/0",
                    "state": "1/2/1",
                    "passive": ["0/0/1", "9/7/9"],
                }
            },
        },
    )
    assert result["success"] is True
    await _state_read_started()
    await knx.assert_read("1/2/1", response=True)

    with patch.object(
        hass.data[KNX_MODULE_KEY].project,
        "get_knxproject",
        AsyncMock(return_value=_addressed_channel_project()),
    ):
        result = await _call_api(
            hass,
            hass_admin_user,
            "knx__describe_entity_group_addresses",
            {"entity_id": "switch.a"},
        )

    assert result["platform"] == "switch"
    assert result["ui"] is True
    assert [
        (
            ga["address"],
            ga["options"],
            ga["in_project"],
            ga["link_count"],
            len(ga["linked"]),
        )
        for ga in result["group_addresses"]
    ] == [
        ("0/0/1", ["ga_switch.passive"], True, 24, 20),
        ("1/1/0", ["ga_switch.write"], True, 1, 1),
        ("1/2/1", ["ga_switch.state"], True, 1, 1),
        ("9/7/9", ["ga_switch.passive"], False, 0, 0),
    ]
    assert result["group_addresses"][1]["linked"] == [
        {
            "device_address": "1.1.1",
            "device_name": "Actuator 1.1.1",
            "channel": "CH-1",
            "channel_name": "Output 1",
            "communication_object": "Switch",
            "number": 10,
        }
    ]
    assert [
        (channel["channel"], channel["group_addresses"])
        for channel in result["channels"]
    ] == [("CH-1", ["1/1/0"]), ("CH-2", ["1/2/1"])]


def test_group_address_options_of_nested_configuration() -> None:
    """Options nested in a group, as the colors of a light, keep their path."""
    assert llm_api._group_address_options(
        {
            "ga_switch": {"write": "3/0/1", "state": None, "passive": []},
            "sync_state": True,
            "color": {
                "ga_hue": {"write": "3/2/1", "state": "3/2/0", "passive": []},
                "ga_saturation": {
                    "write": "3/3/1",
                    "state": None,
                    "passive": ["3/2/0"],
                },
            },
        }
    ) == {
        "3/0/1": ["ga_switch.write"],
        "3/2/1": ["color.ga_hue.write"],
        "3/2/0": ["color.ga_hue.state", "color.ga_saturation.passive"],
        "3/3/1": ["color.ga_saturation.write"],
    }


async def test_describe_entity_group_addresses_of_yaml_entity(
    hass: HomeAssistant, knx: KNXTestKit, hass_admin_user: MockUser
) -> None:
    """A YAML entity has its addresses resolved, without the options they are set in."""
    await knx.setup_integration(
        {SwitchSchema.PLATFORM: {CONF_NAME: "yaml", KNX_ADDRESS: "1/1/0"}}
    )

    with patch.object(
        hass.data[KNX_MODULE_KEY].project,
        "get_knxproject",
        AsyncMock(return_value=_addressed_channel_project()),
    ):
        result = await _call_api(
            hass,
            hass_admin_user,
            "knx__describe_entity_group_addresses",
            {"entity_id": "switch.yaml"},
        )

    assert result["ui"] is False
    assert [(ga["address"], ga["options"]) for ga in result["group_addresses"]] == [
        ("1/1/0", [])
    ]
    assert [channel["channel"] for channel in result["channels"]] == ["CH-1"]


async def test_describe_entity_group_addresses_channel_not_in_device(
    hass: HomeAssistant, knx: KNXTestKit, hass_admin_user: MockUser
) -> None:
    """A channel the device does not list, as in older project data, has no name."""
    await knx.setup_integration()
    await _create_switch(hass, hass_admin_user, "A", "1/1/0")
    project = _addressed_channel_project()
    del project["devices"]["1.1.1"]["channels"]["CH-1"]

    with patch.object(
        hass.data[KNX_MODULE_KEY].project,
        "get_knxproject",
        AsyncMock(return_value=project),
    ):
        result = await _call_api(
            hass,
            hass_admin_user,
            "knx__describe_entity_group_addresses",
            {"entity_id": "switch.a"},
        )

    assert [
        (channel["channel"], channel["channel_name"]) for channel in result["channels"]
    ] == [("CH-1", None)]


@pytest.mark.usefixtures("load_knxproj")
async def test_describe_entity_group_addresses_unknown_entity(
    hass: HomeAssistant, knx: KNXTestKit, hass_admin_user: MockUser
) -> None:
    """An entity that is not a KNX entity is reported as a tool error."""
    await knx.setup_integration()

    with pytest.raises(HomeAssistantError, match="KNX entity not found"):
        await _call_api(
            hass,
            hass_admin_user,
            "knx__describe_entity_group_addresses",
            {"entity_id": "switch.unknown"},
        )
