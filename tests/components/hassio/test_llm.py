"""Tests for the Hass.io LLM tools."""

from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, Mock, call, patch

from aiohasupervisor import SupervisorError
from aiohasupervisor.models import AddonState, LogFormat, LogsOptions, Plugin
from freezegun.api import FrozenDateTimeFactory
import probatio
import pytest
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.hassio.const import DATA_ADDONS_LIST
from homeassistant.components.hassio.llm import (
    SupervisorGetAppsTool,
    SupervisorGetLogsTool,
    SupervisorGetResourceUsageTool,
    async_get_tools,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import llm
from homeassistant.util.json import JsonObjectType

LOGS = {
    "core": (
        "2026-10-20 13:55:00.000+02:00 ERROR (MainThread) "
        "[homeassistant.components.mqtt] Disconnected\n"
        "2026-10-20 13:57:00.000+02:00 INFO (MainThread) "
        "[homeassistant.components.mqtt] Connected\n"
    ),
    "supervisor": (
        "2026-10-20 13:56:00.000+02:00 INFO (MainThread) "
        "[supervisor.apps.app] App core_mosquitto restarted\n"
    ),
    "host": ("2026-10-20 13:54:00.000+02:00 homeassistant kernel: Out of memory\n"),
    "app:core_mosquitto": (
        "2026-10-20 13:54:30.000+02:00 homeassistant addon_core_mosquitto[1]: Exiting\n"
    ),
    "dns": "2026-10-20 13:53:00.000+02:00 homeassistant hassio_dns[1]: Started\n",
}
DEFAULT_RANGE = "realtime=1792496700.000000:1792497601:2000"


def _stream(text: str) -> AsyncIterator[str]:
    """Return the lines of a log as the client streams them."""

    async def _lines() -> AsyncIterator[str]:
        for line in text.splitlines():
            yield line

    return _lines()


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
def supervisor_logs(
    supervisor_client: AsyncMock, freezer: FrozenDateTimeFactory
) -> list[AsyncMock]:
    """Mock the Supervisor logs and freeze the time after them."""
    supervisor_client.homeassistant.logs.side_effect = lambda options: _stream(
        LOGS["core"]
    )
    supervisor_client.supervisor.logs.side_effect = lambda options: _stream(
        LOGS["supervisor"]
    )
    supervisor_client.host.logs.side_effect = lambda options: _stream(LOGS["host"])
    supervisor_client.addons.addon_logs.side_effect = lambda addon, options: _stream(
        LOGS[f"app:{addon}"]
    )
    supervisor_client.plugins.logs.side_effect = lambda plugin, options: _stream(
        LOGS[plugin]
    )
    freezer.move_to("2026-10-20 12:00:00+00:00")
    return [
        supervisor_client.homeassistant.logs,
        supervisor_client.supervisor.logs,
        supervisor_client.host.logs,
        supervisor_client.addons.addon_logs,
        supervisor_client.plugins.logs,
    ]


def _app(slug: str, name: str) -> Mock:
    """Return an installed app."""
    app = Mock(slug=slug)
    app.name = name
    return app


async def test_async_get_tools(
    hass: HomeAssistant, llm_context: llm.LLMContext, snapshot: SnapshotAssertion
) -> None:
    """Test the app tools are registered and logs list installed apps as sources."""
    hass.data[DATA_ADDONS_LIST] = [_app("core_mosquitto", "Mosquitto broker")]

    assert async_get_tools(hass, llm_context, llm.LLM_API_ASSIST) is None
    tools = async_get_tools(hass, llm_context, llm.LLM_API_HOME_ASSISTANT)

    assert tools is not None
    assert [tool.name for tool in tools.tools] == [
        "hassio__get_logs",
        "hassio__get_apps",
        "hassio__get_resource_usage",
    ]
    assert probatio.to_openapi(tools.tools[0].parameters) == snapshot
    assert probatio.to_openapi(tools.tools[1].parameters) == snapshot
    assert tools.tools[1].annotations == llm.ToolAnnotations(
        read_only=True, destructive=False, idempotent=True, open_world=False
    )


@pytest.fixture
def installed_apps(addons_list: AsyncMock) -> AsyncMock:
    """Mock the installed-apps endpoint used by the tool."""
    return addons_list


async def test_get_apps(
    hass: HomeAssistant,
    llm_context: llm.LLMContext,
    installed_apps: AsyncMock,
    snapshot: SnapshotAssertion,
) -> None:
    """Test versions and state are returned for installed apps in name order."""
    installed_apps.return_value = [
        replace(
            installed_apps.return_value[0],
            name="Music Assistant (BETA)",
            slug="d5369777_music_assistant_beta",
            version="2.11.0b8",
            version_latest="2.11.0b9",
        ),
        replace(
            installed_apps.return_value[1], name="File editor", slug="core_configurator"
        ),
    ]
    tool = SupervisorGetAppsTool()

    result = await tool.async_call(hass, llm.ToolInput(tool.name, {}), llm_context)

    assert result == snapshot
    installed_apps.assert_awaited_once_with()


async def test_get_apps_empty(
    hass: HomeAssistant, llm_context: llm.LLMContext, installed_apps: AsyncMock
) -> None:
    """Test a system without installed apps returns an empty list."""
    installed_apps.return_value = []
    tool = SupervisorGetAppsTool()

    result = await tool.async_call(hass, llm.ToolInput(tool.name, {}), llm_context)

    assert result == llm.ToolResult(data={"apps": []})


async def test_get_apps_refreshes_versions_and_state(
    hass: HomeAssistant, llm_context: llm.LLMContext, installed_apps: AsyncMock
) -> None:
    """Test calls read current app details instead of the integration's cached list."""
    app = installed_apps.return_value[0]
    hass.data[DATA_ADDONS_LIST] = [app]
    updated_app = replace(
        app,
        version=app.version_latest,
        update_available=False,
        state=AddonState.STOPPED,
    )
    installed_apps.side_effect = [[app], [updated_app], []]
    tool = SupervisorGetAppsTool()
    tool_input = llm.ToolInput(tool.name, {})

    initial = await tool.async_call(hass, tool_input, llm_context)
    updated = await tool.async_call(hass, tool_input, llm_context)
    removed = await tool.async_call(hass, tool_input, llm_context)

    assert initial.data["apps"][0]["installed_version"] == app.version
    assert updated.data["apps"][0]["installed_version"] == app.version_latest
    assert updated.data["apps"][0]["update_available"] is False
    assert updated.data["apps"][0]["state"] == "stopped"
    assert removed.data["apps"] == []
    assert installed_apps.await_count == 3


async def test_get_apps_error(
    hass: HomeAssistant, llm_context: llm.LLMContext, installed_apps: AsyncMock
) -> None:
    """Test a Supervisor failure is reported instead of looking like no apps are installed."""
    installed_apps.side_effect = SupervisorError("unavailable")
    tool = SupervisorGetAppsTool()

    with pytest.raises(HomeAssistantError, match="Could not list installed apps"):
        await tool.async_call(hass, llm.ToolInput(tool.name, {}), llm_context)


@pytest.mark.usefixtures("host_info", "homeassistant_stats", "supervisor_stats")
async def test_get_resource_usage(
    hass: HomeAssistant,
    llm_context: llm.LLMContext,
    installed_apps: AsyncMock,
    addon_stats: AsyncMock,
) -> None:
    """Test the resource usage of the containers and the host disk."""
    installed_apps.return_value = [
        replace(
            installed_apps.return_value[0], name="Mosquitto", slug="core_mosquitto"
        ),
        # A stopped app has no statistics
        installed_apps.return_value[1],
        # An app that starts already uses resources
        replace(
            installed_apps.return_value[0],
            name="File editor",
            slug="core_configurator",
            state=AddonState.STARTUP,
        ),
    ]
    tool = SupervisorGetResourceUsageTool()
    assert tool.annotations == llm.ToolAnnotations(
        read_only=True, destructive=False, idempotent=True, open_world=False
    )

    result = await tool.async_call(hass, llm.ToolInput(tool.name, {}), llm_context)

    usage = {
        "cpu_percent": 0.99,
        "memory_used_mb": 174.2,
        "memory_limit_mb": 3792.9,
        "memory_used_percent": 4.59,
    }
    assert result == llm.ToolResult(
        data={
            "disk": {
                "total_gb": 100.0,
                "used_gb": 98.4,
                "free_gb": 1.6,
                "life_time_percent": None,
            },
            "containers": [
                {"kind": "core", "name": "Home Assistant Core", "slug": None, **usage},
                {"kind": "supervisor", "name": "Supervisor", "slug": None, **usage},
                {
                    "kind": "app",
                    "name": "File editor",
                    "slug": "core_configurator",
                    **usage,
                },
                {
                    "kind": "app",
                    "name": "Mosquitto",
                    "slug": "core_mosquitto",
                    **usage,
                },
            ],
        }
    )
    assert addon_stats.mock_calls == [call("core_configurator"), call("core_mosquitto")]


@pytest.mark.usefixtures("host_info", "homeassistant_stats", "supervisor_stats")
async def test_get_resource_usage_app_error(
    hass: HomeAssistant,
    llm_context: llm.LLMContext,
    installed_apps: AsyncMock,
    addon_stats: AsyncMock,
) -> None:
    """Test an app whose statistics cannot be read is left out."""
    addon_stats.side_effect = SupervisorError("stopped")
    tool = SupervisorGetResourceUsageTool()

    result = await tool.async_call(hass, llm.ToolInput(tool.name, {}), llm_context)

    assert [container["kind"] for container in result.data["containers"]] == [
        "core",
        "supervisor",
    ]
    addon_stats.assert_awaited_once_with("test")


@pytest.mark.usefixtures("host_info", "supervisor_stats", "installed_apps")
async def test_get_resource_usage_error(
    hass: HomeAssistant, llm_context: llm.LLMContext, homeassistant_stats: AsyncMock
) -> None:
    """Test a Supervisor failure is reported."""
    homeassistant_stats.side_effect = SupervisorError("unavailable")
    tool = SupervisorGetResourceUsageTool()

    with pytest.raises(HomeAssistantError, match="Could not read the resource usage"):
        await tool.async_call(hass, llm.ToolInput(tool.name, {}), llm_context)


@pytest.mark.usefixtures("supervisor_logs")
async def test_get_logs_default(
    hass: HomeAssistant,
    llm_context: llm.LLMContext,
    supervisor_client: AsyncMock,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the core and Supervisor logs are merged by default."""
    tool = SupervisorGetLogsTool({})

    result = await tool.async_call(hass, llm.ToolInput(tool.name, {}), llm_context)

    assert result == snapshot
    expected = [
        call(LogsOptions(format=LogFormat.PLAIN, no_colors=True, range=DEFAULT_RANGE))
    ]
    assert supervisor_client.homeassistant.logs.mock_calls == expected
    assert supervisor_client.supervisor.logs.mock_calls == expected


@pytest.mark.parametrize(
    ("tool_args", "expected_range"),
    [
        pytest.param(
            {
                "start_time": "2026-10-20T02:45:00+02:00",
                "end_time": "2026-10-20T03:00:00+02:00",
            },
            "realtime=1792457100.000000:1792458001:2000",
            id="whole_seconds",
        ),
        pytest.param(
            {
                "start_time": "2026-10-20T02:45:00.500+02:00",
                "end_time": "2026-10-20T03:00:00.500+02:00",
            },
            "realtime=1792457100.500000:1792458001:2000",
            id="fractions",
        ),
        pytest.param(
            {
                "start_time": "2026-10-20T02:45:00+02:00",
                "end_time": "2026-10-20T03:00:00.500+02:00",
                "newest_first": True,
            },
            "realtime=:1792458001.500000:-1999:2000",
            id="newest_first",
        ),
    ],
)
@pytest.mark.usefixtures("supervisor_logs")
async def test_get_logs_time_window(
    hass: HomeAssistant,
    llm_context: llm.LLMContext,
    supervisor_client: AsyncMock,
    tool_args: JsonObjectType,
    expected_range: str,
) -> None:
    """Test the journal returns the oldest or newest lines in the time window."""
    tool = SupervisorGetLogsTool({})

    await tool.async_call(
        hass,
        llm.ToolInput(tool.name, {"source": ["host"], **tool_args}),
        llm_context,
    )

    assert supervisor_client.host.logs.mock_calls[0].args[0].range == expected_range


@pytest.mark.usefixtures("supervisor_logs")
async def test_get_logs_host_and_app(
    hass: HomeAssistant, llm_context: llm.LLMContext, supervisor_client: AsyncMock
) -> None:
    """Test reading the host and app logs in the verbose format."""
    tool = SupervisorGetLogsTool({"core_mosquitto": "Mosquitto broker"})

    result = await tool.async_call(
        hass,
        llm.ToolInput(tool.name, {"source": ["host", "app:core_mosquitto"]}),
        llm_context,
    )

    assert [record["source"] for record in result.data["records"]] == [
        "host",
        "app:core_mosquitto",
    ]
    options = LogsOptions(format=LogFormat.VERBOSE, no_colors=True, range=DEFAULT_RANGE)
    assert supervisor_client.host.logs.mock_calls == [call(options)]
    assert supervisor_client.addons.addon_logs.mock_calls == [
        call("core_mosquitto", options)
    ]


@pytest.mark.usefixtures("supervisor_logs")
async def test_get_logs_plugin(
    hass: HomeAssistant, llm_context: llm.LLMContext, supervisor_client: AsyncMock
) -> None:
    """Test a plugin log is read in the verbose format."""
    tool = SupervisorGetLogsTool({})

    result = await tool.async_call(
        hass, llm.ToolInput(tool.name, {"source": ["dns"]}), llm_context
    )

    assert [record["message"] for record in result.data["records"]] == [
        "homeassistant hassio_dns[1]: Started"
    ]
    assert supervisor_client.plugins.logs.mock_calls == [
        call(
            Plugin.DNS,
            LogsOptions(format=LogFormat.VERBOSE, no_colors=True, range=DEFAULT_RANGE),
        )
    ]


@pytest.mark.usefixtures("supervisor_logs")
async def test_get_logs_source_error(
    hass: HomeAssistant, llm_context: llm.LLMContext, supervisor_client: AsyncMock
) -> None:
    """Test a source that cannot be read does not hide the other sources."""
    supervisor_client.plugins.logs.side_effect = SupervisorError
    tool = SupervisorGetLogsTool({})

    result = await tool.async_call(
        hass, llm.ToolInput(tool.name, {"source": ["core", "dns"]}), llm_context
    )

    assert len(result.data["records"]) == 2
    assert result.data["errors"] == {"dns": "Could not read the dns log"}


@pytest.mark.parametrize(
    "source",
    [
        pytest.param(["app:core_ssh"], id="app_not_installed"),
        pytest.param(["cli"], id="unknown_source"),
        pytest.param([], id="empty"),
        pytest.param(["../supervisor"], id="path_traversal"),
        pytest.param(["app:../../supervisor"], id="app_path_traversal"),
        pytest.param(["app:core_mosquitto/../../host"], id="app_suffix"),
        pytest.param(["core/logs?lines=1"], id="query"),
        pytest.param(["core", "../host"], id="valid_and_invalid"),
    ],
)
async def test_get_logs_invalid_source(
    hass: HomeAssistant,
    llm_context: llm.LLMContext,
    supervisor_logs: list[AsyncMock],
    source: list[str],
) -> None:
    """Test only available sources are accepted, so no request is sent."""
    tool = SupervisorGetLogsTool({"core_mosquitto": "Mosquitto broker"})

    with pytest.raises(probatio.Invalid):
        await tool.async_call(
            hass, llm.ToolInput(tool.name, {"source": source}), llm_context
        )

    for logs in supervisor_logs:
        logs.assert_not_called()


def _microseconds(time: str) -> int:
    """Return a time on 2026-10-20 in microseconds since the epoch."""
    return (
        datetime.fromisoformat(f"2026-10-20 {time}+02:00")
        - datetime(1970, 1, 1, tzinfo=UTC)
    ) // timedelta(microseconds=1)


def _mock_journal(supervisor_client: AsyncMock, journal: list[tuple[str, str]]) -> None:
    """Mock the Supervisor with core lines by the time the journal received them."""

    def _logs(options: LogsOptions) -> AsyncIterator[str]:
        assert options.range is not None
        start, end, *skip, lines = options.range.removeprefix("realtime=").split(":")
        received_lines = [
            "2026-10-20 {}+02:00 INFO (MainThread) [core] {}".format(
                *line.split(" ", 1)
            )
            for received, line in journal
            if int(start.replace(".", "") or 0)
            <= _microseconds(received)
            <= float(end) * 1_000_000
        ]
        return _stream(
            "\n".join(
                # The journal reads back from the end with a negative skip
                received_lines[int(skip[0]) - 1 :]
                if skip
                else received_lines[: int(lines)]
            )
        )

    supervisor_client.homeassistant.logs.side_effect = _logs


@pytest.mark.parametrize("newest_first", [False, True])
async def test_get_logs_received_after_end_time(
    hass: HomeAssistant,
    llm_context: llm.LLMContext,
    supervisor_client: AsyncMock,
    freezer: FrozenDateTimeFactory,
    newest_first: bool,
) -> None:
    """Test a record at the end time that the journal received later is read."""
    freezer.move_to("2026-10-20 12:00:00+00:00")
    _mock_journal(supervisor_client, [("13:55:00.002", "13:55:00.000 At the end")])
    tool = SupervisorGetLogsTool({})

    result = await tool.async_call(
        hass,
        llm.ToolInput(
            tool.name,
            {
                "source": ["core"],
                "end_time": "2026-10-20T13:55:00+02:00",
                "newest_first": newest_first,
            },
        ),
        llm_context,
    )

    assert [record["message"] for record in result.data["records"]] == [
        "INFO (MainThread) [core] At the end"
    ]


@pytest.mark.parametrize(
    ("journal", "pages"),
    [
        pytest.param(
            [
                ("13:50:00.100", "13:50:00.100 First"),
                ("13:50:00.200", "13:50:00.200 Second"),
                ("13:50:00.300", "13:50:00.300 Third"),
            ],
            [
                (["First"], "2026-10-20T04:50:00.101-07:00"),
                (["Second"], "2026-10-20T04:50:00.201-07:00"),
                (["Third"], None),
            ],
            id="busy_second",
        ),
        pytest.param(
            [
                ("13:50:00.000", "13:50:00.000 First"),
                ("13:50:01.000", "13:50:01.000 Third"),
                # Created before the record above, but received after it
                ("13:50:01.010", "13:50:00.950 Second"),
                ("13:50:02.000", "13:50:02.000 Fourth"),
            ],
            [
                (["First"], "2026-10-20T04:50:00.900-07:00"),
                (["Second"], "2026-10-20T04:50:00.951-07:00"),
                (["Third"], "2026-10-20T04:50:01.001-07:00"),
                (["Fourth"], "2026-10-20T04:50:02.001-07:00"),
                ([], None),
            ],
            id="received_out_of_order",
        ),
    ],
)
async def test_get_logs_pages(
    hass: HomeAssistant,
    llm_context: llm.LLMContext,
    supervisor_client: AsyncMock,
    freezer: FrozenDateTimeFactory,
    journal: list[tuple[str, str]],
    pages: list[tuple[list[str], str | None]],
) -> None:
    """Test following next_start_time returns every record once."""
    freezer.move_to("2026-10-20 12:00:00+00:00")
    _mock_journal(supervisor_client, journal)
    tool = SupervisorGetLogsTool({})
    start_time = "2026-10-20T13:45:00+02:00"

    with (
        patch("homeassistant.components.system_log.llm.LOG_QUERY_READ_LINES", 2),
        patch("homeassistant.components.system_log.llm.LOG_QUERY_MAX_READ_LINES", 2),
    ):
        for expected_messages, expected_next_start_time in pages:
            result = await tool.async_call(
                hass,
                llm.ToolInput(
                    tool.name, {"source": ["core"], "start_time": start_time}
                ),
                llm_context,
            )
            assert [record["message"] for record in result.data["records"]] == [
                f"INFO (MainThread) [core] {message}" for message in expected_messages
            ]
            assert result.data.get("next_start_time") == expected_next_start_time
            start_time = expected_next_start_time


@pytest.mark.parametrize(
    ("journal", "pages"),
    [
        pytest.param(
            [
                ("13:50:00.000", "13:50:00.000 First"),
                ("13:50:02.000", "13:50:02.000 Second"),
                ("13:50:04.000", "13:50:04.000 Third"),
            ],
            [
                (["Third"], "2026-10-20T04:50:02.100-07:00"),
                (["Second"], "2026-10-20T04:50:00.100-07:00"),
                (["First"], None),
            ],
            id="in_order",
        ),
        pytest.param(
            [
                ("13:50:00.000", "13:50:00.000 First"),
                ("13:50:02.000", "13:50:02.000 Third"),
                # Created before the record above, but received after it
                ("13:50:02.010", "13:50:01.950 Second"),
                ("13:50:04.000", "13:50:04.000 Fourth"),
            ],
            [
                (["Fourth"], "2026-10-20T04:50:02.050-07:00"),
                # Both lines read are inside the order margin, so more are read
                (["Third", "Second", "First"], None),
            ],
            id="received_out_of_order",
        ),
    ],
)
async def test_get_logs_newest_first_pages(
    hass: HomeAssistant,
    llm_context: llm.LLMContext,
    supervisor_client: AsyncMock,
    freezer: FrozenDateTimeFactory,
    journal: list[tuple[str, str]],
    pages: list[tuple[list[str], str | None]],
) -> None:
    """Test following next_end_time returns every record once."""
    freezer.move_to("2026-10-20 12:00:00+00:00")
    _mock_journal(supervisor_client, journal)
    tool = SupervisorGetLogsTool({})
    tool_args: JsonObjectType = {
        "source": ["core"],
        "start_time": "2026-10-20T13:45:00+02:00",
        "newest_first": True,
    }

    with patch("homeassistant.components.system_log.llm.LOG_QUERY_READ_LINES", 2):
        for expected_messages, expected_next_end_time in pages:
            result = await tool.async_call(
                hass, llm.ToolInput(tool.name, tool_args), llm_context
            )
            assert [record["message"] for record in result.data["records"]] == [
                f"INFO (MainThread) [core] {message}" for message in expected_messages
            ]
            assert result.data.get("next_end_time") == expected_next_end_time
            tool_args["end_time"] = expected_next_end_time


@pytest.mark.parametrize(
    ("max_lines", "messages", "errors"),
    [
        pytest.param(
            64000, ["INFO (MainThread) [core] At the end"], None, id="reads_more_lines"
        ),
        pytest.param(
            2,
            [],
            {"core": "Too many log lines around this time, records can be missing"},
            id="line_limit_reached",
        ),
    ],
)
async def test_get_logs_newest_first_busy_after_end_time(
    hass: HomeAssistant,
    llm_context: llm.LLMContext,
    supervisor_client: AsyncMock,
    freezer: FrozenDateTimeFactory,
    max_lines: int,
    messages: list[str],
    errors: dict[str, str] | None,
) -> None:
    """Test a record at the end time when later lines fill the read.

    More lines are read to find it. An error says that records can be
    missing when the line limit is reached first.
    """
    freezer.move_to("2026-10-20 12:00:00+00:00")
    _mock_journal(
        supervisor_client,
        [
            ("13:50:00.000", "13:50:00.000 At the end"),
            ("13:50:00.400", "13:50:00.400 Later"),
            ("13:50:00.800", "13:50:00.800 Latest"),
        ],
    )
    tool = SupervisorGetLogsTool({})

    with (
        patch("homeassistant.components.system_log.llm.LOG_QUERY_READ_LINES", 2),
        patch(
            "homeassistant.components.system_log.llm.LOG_QUERY_MAX_READ_LINES",
            max_lines,
        ),
    ):
        result = await tool.async_call(
            hass,
            llm.ToolInput(
                tool.name,
                {
                    "source": ["core"],
                    "end_time": "2026-10-20T13:50:00+02:00",
                    "newest_first": True,
                },
            ),
            llm_context,
        )

    assert [record["message"] for record in result.data["records"]] == messages
    assert result.data.get("errors") == errors
