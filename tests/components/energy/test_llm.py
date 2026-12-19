"""Tests for energy LLM tools."""

import asyncio
from collections.abc import Iterator
import json
from pathlib import Path
import threading
from typing import Any
from unittest.mock import patch
import uuid

import probatio
import pytest
from pytest_homeassistant.common import MockUser, mock_storage

from homeassistant.components.energy import DOMAIN, data
from homeassistant.components.energy.data import async_get_manager
from homeassistant.components.energy.llm import async_get_tools
from homeassistant.components.recorder import Recorder
from homeassistant.const import EVENT_HOMEASSISTANT_FINAL_WRITE
from homeassistant.core import Context, HomeAssistant
from homeassistant.helpers import llm
from homeassistant.setup import async_setup_component
from homeassistant.util.file import WriteError, write_utf8_file_atomic
from homeassistant.util.json import load_json

GET_TOOL = "energy__get_preferences"
UPDATE_TOOL = "energy__update_preferences"

GRID_SOURCE = {
    "stat_energy_from": "sensor.grid_import",
    "stat_energy_to": None,
    "stat_cost": None,
    "entity_energy_price": None,
    "number_energy_price": None,
    "stat_compensation": None,
    "entity_energy_price_export": None,
    "number_energy_price_export": None,
}
SOLAR_SOURCE = {
    "stat_energy_from": "sensor.solar",
    "config_entry_solar_forecast": None,
}
BATTERY_SOURCE = {
    "stat_energy_from": "sensor.battery_out",
    "stat_energy_to": "sensor.battery_in",
    "power_config": {"stat_rate_inverted": "sensor.battery_power"},
}
HEAT_SOURCE = {
    "stat_energy_from": "sensor.heat_meter",
    "stat_cost": None,
    "entity_energy_price": None,
    "number_energy_price": 0.12,
}
FIXED_COST = {
    "id": "standing_charge",
    "type": "grid",
    "name": "Standing charge",
    "number_amount": 0.5,
    "entity_amount": None,
    "period": "day",
}
EMPTY_PREFERENCES = {
    "grid_sources": [],
    "solar_sources": [],
    "battery_sources": [],
    "gas_sources": [],
    "water_sources": [],
    "heat_sources": [],
    "home_sources": [],
    "device_consumption": [],
    "device_consumption_water": [],
    "device_consumption_gas": [],
    "device_consumption_heat": [],
    "fixed_costs": [],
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
def disk_sources(request: pytest.FixtureRequest) -> list[dict[str, Any]] | None:
    """Return the initial sources for tests using real storage."""
    return getattr(request, "param", None)


@pytest.fixture
def hass_storage(
    disk_sources: list[dict[str, Any]] | None,
) -> Iterator[dict[str, Any]]:
    """Use real storage when a test supplies initial sources on disk."""
    if disk_sources is not None:
        yield {}
    else:
        with mock_storage() as stored_data:
            yield stored_data


@pytest.fixture
def hass_config_dir(
    hass_tmp_config_dir: str, disk_sources: list[dict[str, Any]] | None
) -> str:
    """Seed native preferences before Energy loads."""
    if disk_sources is not None:
        directory = Path(hass_tmp_config_dir) / ".storage"
        directory.mkdir(exist_ok=True)
        (directory / data.STORAGE_KEY).write_text(
            json.dumps(
                {
                    "version": data.STORAGE_VERSION,
                    "minor_version": data.STORAGE_MINOR_VERSION,
                    "key": data.STORAGE_KEY,
                    "data": {
                        **data.EnergyManager.default_preferences(),
                        "energy_sources": disk_sources,
                    },
                }
            ),
            encoding="utf-8",
        )
    return hass_tmp_config_dir


@pytest.fixture(autouse=True)
async def setup_integration(recorder_mock: Recorder, hass: HomeAssistant) -> None:
    """Set up the integration."""
    assert await async_setup_component(hass, DOMAIN, {})
    assert await async_setup_component(hass, "llm", {})


@pytest.fixture
async def api(
    hass: HomeAssistant, hass_admin_user: MockUser, llm_context: llm.LLMContext
) -> llm.APIInstance:
    """Return the Home Assistant API."""
    llm_context.context = Context(user_id=hass_admin_user.id)
    return await llm.async_get_api(hass, llm.LLM_API_HOME_ASSISTANT, llm_context)


async def test_async_get_tools(
    hass: HomeAssistant, llm_context: llm.LLMContext
) -> None:
    """Test async_get_tools returns tools only for the Home Assistant API."""
    assert async_get_tools(hass, llm_context, llm.LLM_API_ASSIST) is None

    tools = async_get_tools(hass, llm_context, llm.LLM_API_HOME_ASSISTANT)
    assert tools is not None
    assert [tool.name for tool in tools.tools] == [GET_TOOL, UPDATE_TOOL]
    assert all(tool.integration == DOMAIN for tool in tools.tools)


def _objects_without_properties(schema: Any, path: str = "") -> list[str]:
    """Return the paths of objects in an OpenAPI schema that list no properties."""
    if isinstance(schema, list):
        return [
            missing
            for index, item in enumerate(schema)
            for missing in _objects_without_properties(item, f"{path}[{index}]")
        ]
    if not isinstance(schema, dict):
        return []
    missing = (
        [path]
        if schema.get("type") == "object" and not schema.get("properties")
        else []
    )
    for key, value in schema.items():
        missing.extend(_objects_without_properties(value, f"{path}.{key}"))
    return missing


async def test_update_parameters_list_all_properties(api: llm.APIInstance) -> None:
    """Test every object in the update parameters lists its properties.

    Some LLM providers, like Gemini, cannot fill in an object without properties.
    """
    tool = next(tool for tool in api.tools if tool.name == UPDATE_TOOL)
    schema = probatio.to_openapi(
        tool.parameters, custom_serializer=api.custom_serializer
    )
    assert _objects_without_properties(schema) == []


def _fields(schema: Any) -> set[str]:
    """Return the field names of a schema, without the type and removed fields."""
    if isinstance(schema, probatio.All):
        schema = schema.validators[0]
    if isinstance(schema, probatio.Schema):
        schema = schema.schema
    return {
        str(key)
        for key in schema
        if str(key) != "type" and not isinstance(key, probatio.Remove)
    }


@pytest.mark.parametrize(
    ("key", "schema", "power_config_schema"),
    [
        ("grid_sources", data.GRID_SOURCE_SCHEMA, data.POWER_CONFIG_SCHEMA),
        ("solar_sources", data.SOLAR_SOURCE_SCHEMA, None),
        (
            "battery_sources",
            data.BATTERY_SOURCE_SCHEMA,
            data.BATTERY_POWER_CONFIG_SCHEMA,
        ),
        ("gas_sources", data.GAS_SOURCE_SCHEMA, None),
        ("water_sources", data.WATER_SOURCE_SCHEMA, None),
        ("heat_sources", data.HEAT_SOURCE_SCHEMA, None),
        ("home_sources", data.HOME_SOURCE_SCHEMA, None),
        ("fixed_costs", data.FIXED_COST_SCHEMA, None),
    ],
)
async def test_update_parameters_declare_all_fields(
    api: llm.APIInstance,
    key: str,
    schema: probatio.All | probatio.Schema,
    power_config_schema: probatio.All | None,
) -> None:
    """Test the update parameters declare every field of the energy schemas.

    An update replaces a whole list, so a field missing here is lost.
    """
    tool = next(tool for tool in api.tools if tool.name == UPDATE_TOOL)
    item = tool.parameters.schema[key][0]
    assert _fields(item) == _fields(schema)
    if power_config_schema is not None:
        assert _fields(item["power_config"]) == _fields(power_config_schema)


async def test_get_preferences_not_configured(api: llm.APIInstance) -> None:
    """Test getting the preferences before energy is configured."""
    result = await api.async_call_tool(llm.ToolInput(GET_TOOL, {}))

    assert result == llm.ToolResult(data=EMPTY_PREFERENCES)


async def test_get_preferences(hass: HomeAssistant, api: llm.APIInstance) -> None:
    """Test getting the energy sources per type."""
    manager = await async_get_manager(hass)
    await manager.async_update(
        {
            "energy_sources": [
                {"type": "solar", **SOLAR_SOURCE},
                {"type": "grid", **GRID_SOURCE},
            ],
            "device_consumption": [{"stat_consumption": "sensor.fridge"}],
            "fixed_costs": [FIXED_COST],
        }
    )

    result = await api.async_call_tool(llm.ToolInput(GET_TOOL, {}))

    assert result == llm.ToolResult(
        data={
            **EMPTY_PREFERENCES,
            "grid_sources": [GRID_SOURCE],
            "solar_sources": [SOLAR_SOURCE],
            "device_consumption": [{"stat_consumption": "sensor.fridge"}],
            "fixed_costs": [FIXED_COST],
        }
    )


async def test_update_preferences(hass: HomeAssistant, api: llm.APIInstance) -> None:
    """Test that an update replaces only the given lists."""
    manager = await async_get_manager(hass)
    await manager.async_update(
        {
            "energy_sources": [
                {"type": "grid", **GRID_SOURCE},
                {"type": "battery", **BATTERY_SOURCE},
            ]
        }
    )

    result = await api.async_call_tool(
        llm.ToolInput(
            UPDATE_TOOL,
            {
                "solar_sources": [{"stat_energy_from": "sensor.solar"}],
                "device_consumption_water": [{"stat_consumption": "sensor.shower"}],
            },
        )
    )

    assert not result.error
    assert result.data["preferences"] == {
        **EMPTY_PREFERENCES,
        "grid_sources": [GRID_SOURCE],
        "solar_sources": [{"stat_energy_from": "sensor.solar"}],
        # A power_config generates the stat_rate
        "battery_sources": [
            {**BATTERY_SOURCE, "stat_rate": "sensor.battery_power_inverted"}
        ],
        "device_consumption_water": [{"stat_consumption": "sensor.shower"}],
    }
    assert [source["type"] for source in manager.data["energy_sources"]] == [
        "grid",
        "battery",
        "solar",
    ]
    # The sensors do not exist, so validation reports issues for each item
    validation = result.data["validation"]
    assert {key: len(value) for key, value in validation.items()} == {
        **dict.fromkeys(EMPTY_PREFERENCES, 0),
        "grid_sources": 1,
        "solar_sources": 1,
        "battery_sources": 1,
        "device_consumption_water": 1,
    }
    assert validation["solar_sources"][0] == [
        {
            "type": "statistics_not_defined",
            "affected_entities": [["sensor.solar", None]],
            "translation_placeholders": None,
        },
        {
            "type": "entity_not_defined",
            "affected_entities": [["sensor.solar", None]],
            "translation_placeholders": None,
        },
    ]
    assert validation["device_consumption_water"] == [
        [
            {
                "type": "statistics_not_defined",
                "affected_entities": [["sensor.shower", None]],
                "translation_placeholders": None,
            },
            {
                "type": "entity_not_defined",
                "affected_entities": [["sensor.shower", None]],
                "translation_placeholders": None,
            },
        ]
    ]
    # The MCP server encodes the result with the standard JSON encoder
    json.dumps(result.data)


@pytest.mark.parametrize(
    "solar_sources",
    [
        pytest.param([{"stat_energy_from": "sensor.new_solar"}], id="replace"),
        pytest.param([], id="remove"),
    ],
)
async def test_update_sources_preserves_omitted_types(
    hass: HomeAssistant,
    api: llm.APIInstance,
    solar_sources: list[dict[str, str]],
) -> None:
    """Keep the values and native order of sources whose types were omitted."""
    manager = await async_get_manager(hass)
    await manager.async_update(
        {
            "energy_sources": data.ENERGY_SOURCE_SCHEMA(
                [
                    {"type": "heat", **HEAT_SOURCE},
                    {"type": "solar", **SOLAR_SOURCE},
                    {"type": "battery", **BATTERY_SOURCE},
                    {"type": "grid", **GRID_SOURCE},
                ]
            )
        }
    )
    untouched = [
        source for source in manager.data["energy_sources"] if source["type"] != "solar"
    ]

    result = await api.async_call_tool(
        llm.ToolInput(UPDATE_TOOL, {"solar_sources": solar_sources})
    )

    assert not result.error
    assert result.data["preferences"]["solar_sources"] == solar_sources
    assert [
        source for source in manager.data["energy_sources"] if source["type"] != "solar"
    ] == untouched


async def test_update_fixed_costs(hass: HomeAssistant, api: llm.APIInstance) -> None:
    """Test that an update keeps the IDs of the fixed costs and adds missing ones."""
    tax_rebate = {
        "id": "tax_rebate",
        "type": "grid",
        "name": "Tax rebate",
        "number_amount": -10.0,
        "entity_amount": None,
        "period": "month",
    }
    manager = await async_get_manager(hass)
    await manager.async_update(
        {
            "energy_sources": [{"type": "grid", **GRID_SOURCE}],
            "fixed_costs": [FIXED_COST, tax_rebate],
        }
    )
    energy_sources = manager.data["energy_sources"]
    tool_input = llm.ToolInput(
        UPDATE_TOOL,
        {
            "fixed_costs": [
                {**FIXED_COST, "number_amount": 0.6},
                {
                    "type": "grid",
                    "name": "Standing charge",
                    "number_amount": 10,
                    "period": "month",
                },
                {
                    "id": None,
                    "type": "grid",
                    "name": "Tax rebate",
                    "number_amount": -120,
                    "period": "year",
                },
                {
                    "type": "gas",
                    "name": "Network fee",
                    "entity_amount": "sensor.network_fee",
                    "period": "month",
                },
            ]
        },
    )

    result = await api.async_call_tool(tool_input)

    assert not result.error
    fixed_costs = manager.data["fixed_costs"]
    new_ids = [fixed_costs[1]["id"], fixed_costs[3]["id"]]
    assert all(str(uuid.UUID(new_id)) == new_id for new_id in new_ids)
    assert fixed_costs == [
        {**FIXED_COST, "number_amount": 0.6},
        {
            "id": new_ids[0],
            "type": "grid",
            "name": "Standing charge",
            "number_amount": 10.0,
            "entity_amount": None,
            "period": "month",
        },
        {**tax_rebate, "number_amount": -120.0, "period": "year"},
        {
            "id": new_ids[1],
            "type": "gas",
            "name": "Network fee",
            "number_amount": None,
            "entity_amount": "sensor.network_fee",
            "period": "month",
        },
    ]
    assert manager.data["energy_sources"] == energy_sources
    assert result.data["preferences"]["fixed_costs"] == fixed_costs
    assert result.data["validation"]["fixed_costs"] == [
        [],
        [],
        [],
        [
            {
                "type": "entity_not_defined",
                "affected_entities": [["sensor.network_fee", None]],
                "translation_placeholders": None,
            }
        ],
    ]

    # A repeated call finds the fixed costs without ID by type and name
    result = await api.async_call_tool(tool_input)

    assert not result.error
    assert manager.data["fixed_costs"] == fixed_costs


@pytest.mark.parametrize(
    "disk_sources",
    [
        pytest.param(
            [
                {"type": "grid", "stat_energy_from": "sensor.grid_import"},
                {"type": "battery", **BATTERY_SOURCE},
            ],
            id="import-only",
        ),
        pytest.param(
            [
                {"type": "grid", "stat_energy_to": "sensor.grid_export"},
                {"type": "battery", **BATTERY_SOURCE},
            ],
            id="export-only",
        ),
    ],
    indirect=True,
)
async def test_solar_update_preserves_sparse_grid(
    hass: HomeAssistant, api: llm.APIInstance, disk_sources: list[dict[str, Any]]
) -> None:
    """Validate an unrelated edit without filling missing legacy grid fields."""
    result = await api.async_call_tool(
        llm.ToolInput(UPDATE_TOOL, {"solar_sources": [SOLAR_SOURCE]})
    )

    assert not result.error
    assert result.data["preferences"]["grid_sources"] == [
        {key: value for key, value in disk_sources[0].items() if key != "type"}
    ]
    assert len(result.data["validation"]["grid_sources"]) == 1
    assert len(result.data["validation"]["battery_sources"]) == 1
    hass.bus.async_fire(EVENT_HOMEASSISTANT_FINAL_WRITE)
    await hass.async_block_till_done()
    native = load_json(hass.config.path(".storage", data.STORAGE_KEY))
    sources = native["data"]["energy_sources"]
    assert [source for source in sources if source["type"] == "grid"] == [
        disk_sources[0]
    ]
    assert [source for source in sources if source["type"] == "solar"] == [
        {"type": "solar", **SOLAR_SOURCE}
    ]


@pytest.mark.parametrize("disk_sources", [pytest.param([], id="disk")], indirect=True)
@pytest.mark.parametrize("fail", [False, True], ids=["saved", "partial-save"])
async def test_solar_update_concurrent_with_heat_removal(
    hass: HomeAssistant, api: llm.APIInstance, fail: bool
) -> None:
    """Merge a pending Solar edit after the disk-backed Heat removal."""
    initial = await api.async_call_tool(
        llm.ToolInput(UPDATE_TOOL, {"heat_sources": [HEAT_SOURCE]})
    )
    assert not initial.error

    native = hass.config.path(".storage", data.STORAGE_KEY)
    thermal = hass.config.path(".storage", data.THERMAL_STORAGE_KEY)
    output = HEAT_SOURCE["stat_energy_from"]
    original = load_json(thermal)["data"][output]
    saving = asyncio.Event()
    release = threading.Event()

    def write(path: str, *args: Any, **kwargs: Any) -> None:
        if path == thermal and not release.is_set():
            hass.loop.call_soon_threadsafe(saving.set)
            assert release.wait(timeout=10)
            if fail:
                raise WriteError("Write failed")
        write_utf8_file_atomic(path, *args, **kwargs)

    with patch("homeassistant.helpers.storage.write_utf8_file_atomic", new=write):
        removal = hass.async_create_task(
            api.async_call_tool(llm.ToolInput(UPDATE_TOOL, {"heat_sources": []}))
        )
        try:
            await asyncio.wait_for(saving.wait(), timeout=5)
            assert load_json(native)["data"]["energy_sources"] == []
            assert load_json(thermal)["data"][output] == original
            solar = hass.async_create_task(
                api.async_call_tool(
                    llm.ToolInput(UPDATE_TOOL, {"solar_sources": [SOLAR_SOURCE]})
                ),
                eager_start=True,
            )
            assert not solar.done()
        finally:
            release.set()
            removal_result = await removal
        result = await solar

    assert removal_result.error is fail
    assert removal_result.data.get("code") == ("partial_save" if fail else None)
    assert not result.error
    assert result.data["preferences"]["heat_sources"] == []
    assert result.data["preferences"]["solar_sources"] == [SOLAR_SOURCE]
    assert (load_json(thermal)["data"][output] == original) is fail
    retry = await api.async_call_tool(llm.ToolInput(UPDATE_TOOL, {"heat_sources": []}))
    assert not retry.error
    hass.bus.async_fire(EVENT_HOMEASSISTANT_FINAL_WRITE)
    await hass.async_block_till_done()
    assert load_json(native)["data"]["energy_sources"] == [
        {"type": "solar", **SOLAR_SOURCE}
    ]
    retired = load_json(thermal)["data"][output]
    assert retired == {"revision": retired["revision"], "retired": True}
    assert retired["revision"] != original["revision"]


async def test_update_fixed_costs_same_name(
    hass: HomeAssistant, api: llm.APIInstance
) -> None:
    """Test the IDs that fixed costs without ID get when their name is not unique."""
    monthly = {**FIXED_COST, "id": "monthly", "number_amount": 10.0, "period": "month"}
    manager = await async_get_manager(hass)
    await manager.async_update({"fixed_costs": [FIXED_COST, monthly]})
    monthly_without_id = {key: value for key, value in monthly.items() if key != "id"}
    daily_without_id = {key: value for key, value in FIXED_COST.items() if key != "id"}

    # Unchanged fixed costs keep their IDs, also in another order
    result = await api.async_call_tool(
        llm.ToolInput(
            UPDATE_TOOL, {"fixed_costs": [monthly_without_id, daily_without_id]}
        )
    )

    assert not result.error
    assert manager.data["fixed_costs"] == [monthly, FIXED_COST]

    # A changed fixed cost cannot tell which of the two it was
    yearly = {**daily_without_id, "number_amount": 100.0, "period": "year"}
    result = await api.async_call_tool(
        llm.ToolInput(UPDATE_TOOL, {"fixed_costs": [yearly]})
    )

    assert not result.error
    [stored] = manager.data["fixed_costs"]
    assert stored["id"] not in ("standing_charge", "monthly")
    assert stored == {**yearly, "id": stored["id"]}


async def test_update_preferences_round_trip(
    hass: HomeAssistant, api: llm.APIInstance
) -> None:
    """Test that the preferences from the get tool can be sent back unchanged."""
    manager = await async_get_manager(hass)
    await manager.async_update(
        {
            "energy_sources": [
                {"type": "grid", **GRID_SOURCE},
                {"type": "solar", **SOLAR_SOURCE},
                {"type": "battery", **BATTERY_SOURCE},
                {"type": "heat", **HEAT_SOURCE},
            ],
            "fixed_costs": [FIXED_COST],
        }
    )
    stored = manager.data

    preferences = (await api.async_call_tool(llm.ToolInput(GET_TOOL, {}))).data
    result = await api.async_call_tool(llm.ToolInput(UPDATE_TOOL, preferences))

    assert not result.error
    assert manager.data == stored


@pytest.mark.parametrize(
    ("tool_args", "error"),
    [
        (
            {"home_sources": [{"stat_energy_to": "a"}, {"stat_energy_to": "b"}]},
            "Only one home source is allowed",
        ),
        (
            {
                "solar_sources": [{"stat_energy_from": "sensor.solar"}],
                "fixed_costs": [
                    {**FIXED_COST, "entity_amount": "sensor.standing_charge"}
                ],
            },
            "Define either an entity or a fixed number for the amount at '[0]'",
        ),
        (
            {"fixed_costs": [{**FIXED_COST, "period": "week"}]},
            "value must be one of ['day', 'month', 'year'] at '[0].period'",
        ),
        (
            {"fixed_costs": [FIXED_COST, {**FIXED_COST, "type": "gas"}]},
            "Cannot specify standing_charge more than once",
        ),
    ],
)
async def test_update_preferences_invalid(
    hass: HomeAssistant, api: llm.APIInstance, tool_args: dict[str, Any], error: str
) -> None:
    """Test that invalid preferences return an error and change nothing."""
    manager = await async_get_manager(hass)
    await manager.async_update(
        {
            "energy_sources": [{"type": "grid", **GRID_SOURCE}],
            "fixed_costs": [FIXED_COST],
        }
    )
    stored = manager.data

    result = await api.async_call_tool(llm.ToolInput(UPDATE_TOOL, tool_args))

    assert result == llm.ToolResult(data={"error": error}, error=True)
    assert manager.data == stored


@pytest.mark.parametrize(
    "tool_args",
    [
        {"wind_sources": [{"stat_energy_from": "sensor.wind"}]},
        {"device_consumption": [{"name": "Fridge"}]},
        {"device_consumption_gas": "sensor.gas"},
        {"solar_sources": [{"stat_energy_from": "sensor.solar", "type": "grid"}]},
        {"fixed_costs": [{**FIXED_COST, "amount": 0.5}]},
    ],
)
async def test_update_preferences_invalid_args(
    api: llm.APIInstance, tool_args: dict[str, Any]
) -> None:
    """Test that invalid arguments are rejected."""
    with pytest.raises(probatio.Invalid):
        await api.async_call_tool(llm.ToolInput(UPDATE_TOOL, tool_args))
