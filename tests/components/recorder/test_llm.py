"""Test the recorder LLM tools."""

from datetime import UTC, datetime
from typing import Any
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
import probatio
import pytest
from pytest_homeassistant.common import MockUser
from pytest_homeassistant.components.recorder.common import async_wait_recording_done
from sqlalchemy.exc import OperationalError
from syrupy.assertion import SnapshotAssertion
from syrupy.filters import props

from homeassistant.components.recorder import Recorder
from homeassistant.components.recorder.const import DOMAIN
from homeassistant.components.recorder.database_usage import (
    REFRESH_INTERVAL,
    DatabaseUsage,
    get_database_usage,
)
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import llm
from homeassistant.setup import async_setup_component

TOOL_NAME = "recorder__get_database_usage"
GET_DATABASE_USAGE = (
    "homeassistant.components.recorder.database_usage.get_database_usage"
)
START = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
USAGE: DatabaseUsage = {
    "generated_at": START,
    "duration": 0.5,
    "total_bytes": 100000,
    "free_bytes": 4096,
    "wal_bytes": 1024,
    "tables": [
        {"table": "statistics", "bytes": 20000},
        {"table": "states", "bytes": 50000},
        {"table": "state_attributes", "bytes": 25000},
    ],
    "entities": [
        {
            "entity_id": "device_tracker.phone",
            "states": 300,
            "states_bytes": 15000,
            "attributes_bytes": 9000,
        },
        {
            "entity_id": "sensor.power",
            "states": 500,
            "states_bytes": 25000,
            "attributes_bytes": 1000,
        },
        {
            "entity_id": "device_tracker.tablet",
            "states": 100,
            "states_bytes": 5000,
            "attributes_bytes": 12000,
        },
        {
            "entity_id": "device_tracker.watch",
            "states": 10,
            "states_bytes": 500,
            "attributes_bytes": 300,
        },
        {
            "entity_id": None,
            "states": 90,
            "states_bytes": 4500,
            "attributes_bytes": 2700,
        },
    ],
    "statistics": [
        {
            "statistic_id": "sensor.power",
            "source": "recorder",
            "statistics": 100,
            "statistics_short_term": 300,
            "statistics_bytes": 5000,
            "statistics_short_term_bytes": 15000,
        },
        {
            "statistic_id": "test:external",
            "source": "test",
            "statistics": 10,
            "statistics_short_term": 0,
            "statistics_bytes": 500,
            "statistics_short_term_bytes": 0,
        },
    ],
}
USAGE_WITHOUT_BYTES: DatabaseUsage = {
    **USAGE,
    "tables": None,
    "entities": [
        {**entity, "states_bytes": None, "attributes_bytes": None}
        for entity in USAGE["entities"]
    ],
    "statistics": [
        {**statistic, "statistics_bytes": None, "statistics_short_term_bytes": None}
        for statistic in USAGE["statistics"]
    ],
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
    recorder_mock: Recorder,
    hass: HomeAssistant,
    hass_admin_user: MockUser,
    llm_context: llm.LLMContext,
) -> llm.APIInstance:
    """Set up the llm component and return the Home Assistant LLM API."""
    assert await async_setup_component(hass, "llm", {})
    llm_context.context = Context(user_id=hass_admin_user.id)
    return await llm.async_get_api(hass, llm.LLM_API_HOME_ASSISTANT, llm_context)


async def _call(llm_api: llm.APIInstance, **tool_args: Any) -> Any:
    """Call the tool and return its data."""
    result = await llm_api.async_call_tool(llm.ToolInput(TOOL_NAME, tool_args))
    assert not result.error
    return result.data


async def test_tool_exposure_and_schema(
    llm_api: llm.APIInstance,
    hass: HomeAssistant,
    llm_context: llm.LLMContext,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the tool is only exposed on the Home Assistant API."""
    assist_api = await llm.async_get_api(hass, llm.LLM_API_ASSIST, llm_context)
    assert all(tool.name != TOOL_NAME for tool in assist_api.tools)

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
    ("usage", "tool_args"),
    [
        pytest.param(USAGE, {}, id="all"),
        pytest.param(USAGE, {"entity_id": "Device_Tracker.*"}, id="pattern"),
        pytest.param(
            USAGE,
            {"entity_id": ["device_tracker.*", "sensor.power"], "limit": 2},
            id="limit",
        ),
        pytest.param(USAGE, {"include_statistics": True}, id="statistics"),
        pytest.param(
            USAGE,
            {"entity_id": "sensor.*", "include_statistics": True},
            id="statistics_pattern",
        ),
        pytest.param(
            USAGE_WITHOUT_BYTES,
            {"include_statistics": True},
            id="without_bytes",
        ),
    ],
)
async def test_get_database_usage(
    llm_api: llm.APIInstance,
    usage: DatabaseUsage,
    tool_args: dict[str, Any],
    snapshot: SnapshotAssertion,
) -> None:
    """Test the usage report is filtered, sorted and summed."""
    with patch(GET_DATABASE_USAGE, return_value=usage):
        result = await _call(llm_api, **tool_args)

    # The database engine depends on the test run
    assert result == snapshot(exclude=props("settings"))


@pytest.mark.parametrize(
    "recorder_config",
    [
        {
            "purge_keep_days": 3,
            "auto_purge": False,
            "auto_repack": False,
            "commit_interval": 2,
            "exclude": {"entities": ["device_tracker.watch"]},
        }
    ],
)
async def test_get_database_usage_settings(
    recorder_mock: Recorder, llm_api: llm.APIInstance
) -> None:
    """Test the report gives the recorder settings and which entities it records."""
    with patch(GET_DATABASE_USAGE, return_value=USAGE):
        result = await _call(llm_api, entity_id="device_tracker.*")

    assert result["settings"] == {
        "database": recorder_mock.dialect_name,
        "purge_keep_days": 3,
        "auto_purge": False,
        "auto_repack": False,
        "commit_interval": 2,
    }
    assert {
        item["entity_id"]: item["recorded"] for item in result["entities"]["items"]
    } == {
        "device_tracker.phone": True,
        "device_tracker.tablet": True,
        "device_tracker.watch": False,
    }


@pytest.mark.parametrize(
    ("refresh", "runs"),
    [
        pytest.param(False, 1, id="cached"),
        pytest.param(True, 2, id="refresh"),
    ],
)
async def test_get_database_usage_cached(
    llm_api: llm.APIInstance,
    freezer: FrozenDateTimeFactory,
    refresh: bool,
    runs: int,
) -> None:
    """Test the last report is used unless a refresh is asked for."""
    freezer.move_to(START)

    with patch(GET_DATABASE_USAGE, wraps=get_database_usage) as mock_usage:
        await _call(llm_api)
        freezer.tick(REFRESH_INTERVAL)
        result = await _call(llm_api, refresh=refresh)

    assert mock_usage.call_count == runs
    assert result["generated_at"] == (START + REFRESH_INTERVAL * (runs - 1)).isoformat()


async def test_get_database_usage_recorded(
    llm_api: llm.APIInstance, hass: HomeAssistant
) -> None:
    """Test the report counts the recorded states of matching entities."""
    for value in range(3):
        hass.states.async_set("device_tracker.phone", str(value))
    hass.states.async_set("device_tracker.watch", "home")
    hass.states.async_set("sensor.power", "1")
    await async_wait_recording_done(hass)

    result = await _call(llm_api, entity_id="device_tracker.*")

    assert [
        (item["entity_id"], item["states"]) for item in result["entities"]["items"]
    ] == [("device_tracker.phone", 3), ("device_tracker.watch", 1)]
    assert result["entities"]["rows"] == 4
    assert result["total_bytes"] > 0


@pytest.mark.parametrize(
    ("migrating", "ready", "error"),
    [
        pytest.param(
            True, True, "The recorder database is being migrated", id="migration"
        ),
        pytest.param(
            False, False, "The recorder database is not available", id="not_ready"
        ),
    ],
)
async def test_get_database_usage_unavailable(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    llm_api: llm.APIInstance,
    migrating: bool,
    ready: bool,
    error: str,
) -> None:
    """Test no report is made while the database cannot be read."""
    db_ready = hass.loop.create_future()
    db_ready.set_result(ready)

    with (
        patch.object(recorder_mock, "migration_in_progress", migrating),
        patch.object(recorder_mock, "async_db_ready", db_ready),
        patch(GET_DATABASE_USAGE) as mock_usage,
        pytest.raises(HomeAssistantError, match=error),
    ):
        await _call(llm_api)

    mock_usage.assert_not_called()


async def test_get_database_usage_database_error(llm_api: llm.APIInstance) -> None:
    """Test a database error while analyzing becomes a tool error."""
    with (
        patch(
            GET_DATABASE_USAGE,
            side_effect=OperationalError("SELECT", {}, Exception("connection lost")),
        ),
        pytest.raises(
            HomeAssistantError, match="The recorder database could not be analyzed"
        ),
    ):
        await _call(llm_api)
