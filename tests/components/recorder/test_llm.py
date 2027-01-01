"""Test the recorder LLM tools."""

from datetime import UTC, datetime, timedelta
from functools import partial
from typing import Any
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
import probatio
import pytest
from pytest_homeassistant.common import MockUser
from pytest_homeassistant.components.recorder.common import (
    async_recorder_block_till_done,
    async_wait_recording_done,
)
from syrupy.assertion import SnapshotAssertion
from syrupy.filters import props

from homeassistant.components.recorder import Recorder, get_instance
from homeassistant.components.recorder.const import DOMAIN
from homeassistant.components.recorder.database_usage import (
    REFRESH_INTERVAL,
    DatabaseUsage,
    get_database_usage,
)
from homeassistant.components.recorder.models import (
    StatisticData,
    StatisticMeanType,
    StatisticMetaData,
)
from homeassistant.components.recorder.statistics import (
    async_add_external_statistics,
    async_import_statistics,
    get_metadata,
    statistics_during_period,
)
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import llm
from homeassistant.setup import async_setup_component

TOOL_NAME = "recorder__get_database_usage"
VALIDATE_TOOL = "recorder__validate_statistics"
ADJUST_TOOL = "recorder__adjust_statistics_sum"
CLEAR_TOOL = "recorder__clear_statistics"
CHANGE_UNIT_TOOL = "recorder__change_statistics_unit"
ENERGY_ID = "sensor.energy"
EXTERNAL_ID = "test:energy"
TEMPERATURE_ID = "sensor.temperature"
COUNT_ID = "sensor.count"
EMPTY_UNIT_ID = "sensor.empty_unit"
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


@pytest.fixture
async def mock_statistics(
    recorder_mock: Recorder, hass: HomeAssistant, llm_api: llm.APIInstance
) -> None:
    """Add statistics of four meters and of a temperature."""
    energy: StatisticMetaData = {
        "has_sum": True,
        "mean_type": StatisticMeanType.NONE,
        "name": None,
        "source": DOMAIN,
        "statistic_id": ENERGY_ID,
        "unit_class": "energy",
        "unit_of_measurement": "kWh",
    }
    sums: list[StatisticData] = [
        {"start": START + timedelta(hours=hour), "state": total, "sum": total}
        for hour, total in enumerate((2, 3, 5))
    ]
    async_import_statistics(hass, energy, sums)
    async_add_external_statistics(
        hass, energy | {"source": "test", "statistic_id": EXTERNAL_ID}, sums
    )
    async_import_statistics(
        hass,
        energy
        | {"statistic_id": COUNT_ID, "unit_class": None, "unit_of_measurement": None},
        sums,
    )
    async_import_statistics(
        hass,
        energy
        | {
            "statistic_id": EMPTY_UNIT_ID,
            "unit_class": None,
            "unit_of_measurement": "",
        },
        sums,
    )
    async_import_statistics(
        hass,
        {
            "has_sum": False,
            "mean_type": StatisticMeanType.ARITHMETIC,
            "name": None,
            "source": DOMAIN,
            "statistic_id": TEMPERATURE_ID,
            "unit_class": "temperature",
            "unit_of_measurement": "°C",
        },
        [{"start": START, "mean": 20, "min": 19, "max": 21}],
    )
    await async_wait_recording_done(hass)


async def _call_tool(llm_api: llm.APIInstance, name: str, **tool_args: Any) -> Any:
    """Call a tool and return its data."""
    result = await llm_api.async_call_tool(llm.ToolInput(name, tool_args))
    assert not result.error
    return result.data


async def _call(llm_api: llm.APIInstance, **tool_args: Any) -> Any:
    """Call the database usage tool and return its data."""
    return await _call_tool(llm_api, TOOL_NAME, **tool_args)


async def _sums(hass: HomeAssistant, statistic_id: str) -> list[float | None]:
    """Return the hourly sums of a statistic."""
    rows = await get_instance(hass).async_add_executor_job(
        statistics_during_period,
        hass,
        START,
        None,
        {statistic_id},
        "hour",
        None,
        {"sum"},
    )
    return [row["sum"] for row in rows.get(statistic_id, [])]


async def _metadata(hass: HomeAssistant, statistic_id: str) -> StatisticMetaData:
    """Return the metadata of a statistic."""
    metadata = await get_instance(hass).async_add_executor_job(
        partial(get_metadata, hass, statistic_ids={statistic_id})
    )
    return metadata[statistic_id][1]


async def test_tool_exposure_and_schema(
    llm_api: llm.APIInstance,
    hass: HomeAssistant,
    llm_context: llm.LLMContext,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the tool is only exposed on the Home Assistant API."""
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
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    refresh: bool,
    runs: int,
) -> None:
    """Test the last report is used unless a refresh is asked for."""
    freezer.move_to(START)

    with patch(GET_DATABASE_USAGE, wraps=get_database_usage) as mock_usage:
        await _call(llm_api)
        # A callback of the run stores the report. It is still queued when the
        # run ended before the event loop started to wait for it.
        await hass.async_block_till_done()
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


@pytest.mark.usefixtures("mock_statistics")
async def test_validate_statistics(
    hass: HomeAssistant, llm_api: llm.APIInstance, snapshot: SnapshotAssertion
) -> None:
    """Test the problems of the statistics are listed."""
    assert await async_setup_component(hass, "sensor", {})
    # The recorder loads the sensor platform in its own thread
    await async_recorder_block_till_done(hass)
    assert await _call_tool(llm_api, VALIDATE_TOOL) == snapshot(name="no_state")

    hass.states.async_set(
        ENERGY_ID,
        "5",
        {"state_class": "total_increasing", "unit_of_measurement": "cats"},
    )
    hass.states.async_set(
        TEMPERATURE_ID,
        "20",
        {"state_class": "measurement", "unit_of_measurement": "°C"},
    )
    assert await _call_tool(llm_api, VALIDATE_TOOL) == snapshot(name="units_changed")


@pytest.mark.parametrize(
    ("statistic_id", "tool_args", "sums"),
    [
        pytest.param(
            ENERGY_ID,
            {"adjustment": -1, "adjustment_unit": "kWh"},
            [2, 2, 4],
            id="entity",
        ),
        pytest.param(
            EXTERNAL_ID,
            {"adjustment": -1, "adjustment_unit": "kWh"},
            [2, 2, 4],
            id="external",
        ),
        pytest.param(
            COUNT_ID,
            {"adjustment": -1, "adjustment_unit": ""},
            [2, 2, 4],
            id="no_unit",
        ),
        pytest.param(
            EMPTY_UNIT_ID,
            {"adjustment": -1, "adjustment_unit": ""},
            [2, 2, 4],
            id="empty_unit",
        ),
        pytest.param(
            ENERGY_ID,
            {"adjustment": 500, "adjustment_unit": "Wh"},
            [2, 3.5, 5.5],
            id="other_unit",
        ),
    ],
)
@pytest.mark.usefixtures("mock_statistics")
async def test_adjust_statistics_sum(
    hass: HomeAssistant,
    llm_api: llm.APIInstance,
    statistic_id: str,
    tool_args: dict[str, Any],
    sums: list[float],
    snapshot: SnapshotAssertion,
) -> None:
    """Test the sum changes from the hour that holds the given time on."""
    result = await _call_tool(
        llm_api,
        ADJUST_TOOL,
        statistic_id=statistic_id,
        start_time="2026-01-01T13:30:15+00:00",
        **tool_args,
    )

    assert result == snapshot
    assert await _sums(hass, statistic_id) == pytest.approx(sums)


@pytest.mark.parametrize(
    ("tool_args", "error"),
    [
        pytest.param(
            {"statistic_id": "sensor.unknown"},
            "No statistics are recorded for: sensor.unknown",
            id="unknown",
        ),
        pytest.param(
            {"statistic_id": TEMPERATURE_ID},
            "The statistic 'sensor.temperature' has no sum",
            id="no_sum",
        ),
        pytest.param({"start_time": "yesterday"}, "Invalid start_time", id="time"),
        pytest.param(
            {"adjustment": "nan"}, "The adjustment must be a finite number", id="nan"
        ),
        pytest.param(
            {"adjustment": "-inf"},
            "The adjustment must be a finite number",
            id="infinity",
        ),
        pytest.param(
            {"adjustment_unit": "cats"}, "Cannot convert cats to kWh", id="unit"
        ),
    ],
)
@pytest.mark.usefixtures("mock_statistics")
async def test_adjust_statistics_sum_invalid(
    hass: HomeAssistant,
    llm_api: llm.APIInstance,
    tool_args: dict[str, Any],
    error: str,
) -> None:
    """Test an adjustment that cannot be made changes nothing."""
    args = {
        "statistic_id": ENERGY_ID,
        "start_time": "2026-01-01T13:00:00+00:00",
        "adjustment": -1,
        "adjustment_unit": "kWh",
    } | tool_args
    with pytest.raises(HomeAssistantError, match=error):
        await _call_tool(llm_api, ADJUST_TOOL, **args)

    assert await _sums(hass, ENERGY_ID) == pytest.approx([2, 3, 5])


@pytest.mark.usefixtures("mock_statistics")
async def test_clear_statistics(hass: HomeAssistant, llm_api: llm.APIInstance) -> None:
    """Test all statistics of the IDs are deleted."""
    result = await _call_tool(
        llm_api, CLEAR_TOOL, statistic_ids=[ENERGY_ID, TEMPERATURE_ID]
    )

    assert result == {"cleared": [ENERGY_ID, TEMPERATURE_ID]}
    assert await _sums(hass, ENERGY_ID) == []
    assert await _sums(hass, EXTERNAL_ID) == pytest.approx([2, 3, 5])
    with pytest.raises(HomeAssistantError, match="No statistics are recorded"):
        await _call_tool(llm_api, CLEAR_TOOL, statistic_ids=[ENERGY_ID])


@pytest.mark.usefixtures("mock_statistics")
async def test_clear_statistics_time_span(
    hass: HomeAssistant, llm_api: llm.APIInstance
) -> None:
    """Test only the periods in the time span are deleted."""
    await _call_tool(
        llm_api,
        CLEAR_TOOL,
        statistic_ids=[ENERGY_ID],
        start_time="2026-01-01T13:00:00+00:00",
        end_time="2026-01-01T14:00:00+00:00",
    )

    assert await _sums(hass, ENERGY_ID) == pytest.approx([2, 5])


@pytest.mark.parametrize(
    ("tool_args", "error"),
    [
        pytest.param(
            {"statistic_ids": [ENERGY_ID, "sensor.unknown"]},
            "No statistics are recorded for: sensor.unknown",
            id="unknown",
        ),
        pytest.param(
            {"start_time": "2026-01-01T13:00:00+00:00"},
            "Give both start_time and end_time",
            id="one_time",
        ),
        pytest.param(
            {
                "start_time": "2026-01-01T14:00:00+00:00",
                "end_time": "2026-01-01T13:00:00+00:00",
            },
            "start_time must be before end_time",
            id="time_order",
        ),
        pytest.param(
            {"start_time": "2026-01-01T13:00:00+00:00", "end_time": "later"},
            "Invalid end_time",
            id="time",
        ),
    ],
)
@pytest.mark.usefixtures("mock_statistics")
async def test_clear_statistics_invalid(
    hass: HomeAssistant,
    llm_api: llm.APIInstance,
    tool_args: dict[str, Any],
    error: str,
) -> None:
    """Test a delete that cannot be made deletes nothing."""
    with pytest.raises(HomeAssistantError, match=error):
        await _call_tool(
            llm_api, CLEAR_TOOL, **{"statistic_ids": [ENERGY_ID]} | tool_args
        )

    assert await _sums(hass, ENERGY_ID) == pytest.approx([2, 3, 5])


@pytest.mark.parametrize(
    ("statistic_id", "tool_args", "sums", "unit", "unit_class"),
    [
        pytest.param(
            ENERGY_ID,
            {"unit_of_measurement": "Wh", "convert": True},
            [2000, 3000, 5000],
            "Wh",
            "energy",
            id="convert",
        ),
        pytest.param(
            EXTERNAL_ID,
            {"unit_of_measurement": "Wh", "convert": False},
            [2, 3, 5],
            "Wh",
            "energy",
            id="unit_only",
        ),
        pytest.param(
            ENERGY_ID,
            {"unit_of_measurement": "cats", "convert": False},
            [2, 3, 5],
            "cats",
            None,
            id="unknown_unit",
        ),
        pytest.param(
            ENERGY_ID,
            {"unit_of_measurement": "", "convert": False},
            [2, 3, 5],
            None,
            "unitless",
            id="no_unit",
        ),
        pytest.param(
            ENERGY_ID,
            {"unit_of_measurement": "W", "convert": False, "unit_class": "power"},
            [2, 3, 5],
            "W",
            "power",
            id="unit_class",
        ),
    ],
)
@pytest.mark.usefixtures("mock_statistics")
async def test_change_statistics_unit(
    hass: HomeAssistant,
    llm_api: llm.APIInstance,
    statistic_id: str,
    tool_args: dict[str, Any],
    sums: list[float],
    unit: str | None,
    unit_class: str | None,
) -> None:
    """Test the unit changes, and the values only when they are converted."""
    result = await _call_tool(
        llm_api, CHANGE_UNIT_TOOL, statistic_id=statistic_id, **tool_args
    )

    assert result == {
        "statistic_id": statistic_id,
        "old_unit_of_measurement": "kWh",
        "unit_of_measurement": unit,
        "converted": tool_args["convert"],
    }
    assert await _sums(hass, statistic_id) == pytest.approx(sums)
    metadata = await _metadata(hass, statistic_id)
    assert metadata["unit_of_measurement"] == unit
    assert metadata["unit_class"] == unit_class


@pytest.mark.parametrize(
    ("tool_args", "error"),
    [
        pytest.param(
            {"statistic_id": "sensor.unknown"},
            "No statistics are recorded for: sensor.unknown",
            id="unknown",
        ),
        pytest.param(
            {"unit_of_measurement": "kWh"}, "The unit is already kWh", id="same_unit"
        ),
        pytest.param(
            {"statistic_id": EXTERNAL_ID},
            "Only the statistics of an entity can be converted",
            id="external",
        ),
        pytest.param(
            {"unit_of_measurement": "W"}, "Can't convert kWh to W", id="other_class"
        ),
        pytest.param(
            {"unit_of_measurement": ""}, "Can't convert kWh to None", id="no_unit"
        ),
    ],
)
@pytest.mark.usefixtures("mock_statistics")
async def test_change_statistics_unit_invalid(
    hass: HomeAssistant,
    llm_api: llm.APIInstance,
    tool_args: dict[str, Any],
    error: str,
) -> None:
    """Test a unit change that cannot be made changes nothing."""
    args = {
        "statistic_id": ENERGY_ID,
        "unit_of_measurement": "Wh",
        "convert": True,
    } | tool_args
    with pytest.raises(HomeAssistantError, match=error):
        await _call_tool(llm_api, CHANGE_UNIT_TOOL, **args)

    assert await _sums(hass, ENERGY_ID) == pytest.approx([2, 3, 5])
    assert (await _metadata(hass, ENERGY_ID))["unit_of_measurement"] == "kWh"


@pytest.mark.usefixtures("mock_statistics")
async def test_change_statistics_unit_from_no_unit(
    hass: HomeAssistant, llm_api: llm.APIInstance
) -> None:
    """Test statistics without a unit are converted to a percentage."""
    await _call_tool(
        llm_api,
        CHANGE_UNIT_TOOL,
        statistic_id=ENERGY_ID,
        unit_of_measurement="",
        convert=False,
    )

    result = await _call_tool(
        llm_api,
        CHANGE_UNIT_TOOL,
        statistic_id=ENERGY_ID,
        unit_of_measurement="%",
        convert=True,
    )

    assert result == {
        "statistic_id": ENERGY_ID,
        "old_unit_of_measurement": None,
        "unit_of_measurement": "%",
        "converted": True,
    }
    assert await _sums(hass, ENERGY_ID) == pytest.approx([200, 300, 500])
    assert (await _metadata(hass, ENERGY_ID))["unit_of_measurement"] == "%"


@pytest.mark.usefixtures("mock_statistics")
async def test_recorder_busy(llm_api: llm.APIInstance) -> None:
    """Test the result tells when the recorder does not finish in time."""
    with (
        patch("homeassistant.components.recorder.llm._TASK_TIMEOUT", 0),
        patch("homeassistant.components.recorder.llm.SynchronizeTask"),
    ):
        result = await _call_tool(llm_api, CLEAR_TOOL, statistic_ids=[ENERGY_ID])

    assert result == {
        "cleared": [ENERGY_ID],
        "pending": (
            "The recorder is busy. The change is queued and is applied later. "
            "Do not repeat the call."
        ),
    }
