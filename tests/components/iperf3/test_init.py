"""Test the Iperf3 integration setup and test scheduling."""

import asyncio
from collections.abc import Callable
from contextlib import AbstractContextManager, nullcontext
import gc
import logging
import threading
import time
from unittest.mock import AsyncMock, MagicMock, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.iperf3 import Iperf3Data
from homeassistant.components.iperf3.const import (
    CONF_DURATION,
    DEFAULT_INTERVAL,
    DEFAULT_PORT,
    DOMAIN,
)
from homeassistant.config_entries import SOURCE_USER, ConfigEntryState
from homeassistant.const import (
    CONF_HOST,
    CONF_HOSTS,
    CONF_PARALLEL,
    CONF_PORT,
    CONF_PROTOCOL,
    EVENT_HOMEASSISTANT_STOP,
)
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import issue_registry as ir
from homeassistant.setup import async_setup_component

from . import HOST_1, HOST_2, BlockingRun, setup_iperf3

DOWNLOAD_ENTITY_ID_1 = "sensor.192_168_1_10_download"
DOWNLOAD_ENTITY_ID_2 = "sensor.192_168_1_11_download"
UPLOAD_ENTITY_ID_1 = "sensor.192_168_1_10_upload"
UPLOAD_ENTITY_ID_2 = "sensor.192_168_1_11_upload"


def _speedtest(hass: HomeAssistant, host: str) -> asyncio.Task[None]:
    """Call the speedtest action for a host in a task."""
    return hass.async_create_task(
        hass.services.async_call(DOMAIN, "speedtest", {"host": host}, blocking=True)
    )


@pytest.mark.usefixtures("iperf3")
async def test_entry_setup_unload(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """Test integration setup and unload."""

    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.LOADED

    assert await hass.config_entries.async_unload(config_entry.entry_id)

    assert config_entry.state is ConfigEntryState.NOT_LOADED


@pytest.mark.usefixtures("iperf3")
async def test_import(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test yaml import."""

    await async_setup_component(
        hass,
        DOMAIN,
        {
            DOMAIN: {
                CONF_HOSTS: [
                    {
                        CONF_HOST: "speedtest.example.com",
                        CONF_PORT: 5201,
                        CONF_DURATION: 10,
                        CONF_PARALLEL: 1,
                        CONF_PROTOCOL: "tcp",
                    }
                ]
            }
        },
    )

    await hass.async_block_till_done()

    assert len(mock_setup_entry.mock_calls) == 1
    assert len(entries := hass.config_entries.async_entries(DOMAIN)) == 1

    assert entries[0].title == "speedtest.example.com"
    assert entries[0].data == {
        CONF_HOST: "speedtest.example.com",
        CONF_PORT: 5201,
    }
    assert entries[0].options == {
        CONF_DURATION: 10,
        CONF_PARALLEL: 1,
        CONF_PROTOCOL: "tcp",
    }

    assert issue_registry.async_get_issue(
        domain=DOMAIN, issue_id=f"deprecated_yaml_{DOMAIN}"
    )


async def test_import_error(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
    issue_registry: ir.IssueRegistry,
    iperf3: AsyncMock,
    snapshot: SnapshotAssertion,
) -> None:
    """Test yaml import aborts with error."""

    iperf3.run.side_effect = ValueError

    await async_setup_component(
        hass,
        DOMAIN,
        {
            DOMAIN: {
                CONF_HOSTS: [
                    {
                        CONF_HOST: "speedtest.example.com",
                        CONF_PORT: 5201,
                        CONF_DURATION: 10,
                        CONF_PARALLEL: 1,
                        CONF_PROTOCOL: "tcp",
                    }
                ]
            }
        },
    )

    await hass.async_block_till_done()

    assert len(mock_setup_entry.mock_calls) == 0
    assert len(hass.config_entries.async_entries(DOMAIN)) == 0

    assert not issue_registry.async_get_issue(
        domain=DOMAIN, issue_id=f"deprecated_yaml_{DOMAIN}"
    )

    issue = issue_registry.async_get_issue(
        domain=DOMAIN,
        issue_id="deprecated_yaml_import_issue_error_speedtest.example.com",
    )
    assert issue
    assert issue.translation_placeholders == snapshot


async def test_scheduled_tests_do_not_overlap(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, mock_client: AsyncMock
) -> None:
    """Test that the tests of several hosts run one after another.

    libiperf and the iperf3 wrapper are not thread safe, so tests running at the
    same time in different executor threads corrupt each other.
    """
    # Each test runs long enough for another host's test to start meanwhile.
    run = mock_client.run.side_effect = BlockingRun(hold=0.1)
    await setup_iperf3(hass, [HOST_1, HOST_2], manual=False)

    freezer.tick(DEFAULT_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert run.max_running == 1
    # A download and an upload test for each host.
    assert mock_client.run.call_count == 4
    assert hass.states.get(DOWNLOAD_ENTITY_ID_1).state == "200.0"
    assert hass.states.get(UPLOAD_ENTITY_ID_1).state == "100.0"
    assert hass.states.get(DOWNLOAD_ENTITY_ID_2).state == "200.0"
    assert hass.states.get(UPLOAD_ENTITY_ID_2).state == "100.0"


async def test_waiting_hosts_do_not_hold_executor_threads(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, blocking_run: BlockingRun
) -> None:
    """Test that a host waiting for another host's test doesn't occupy a worker.

    A test can hang inside libiperf. The hosts queued behind it must wait in the
    event loop, not in executor threads, or enough of them exhaust the executor.
    """
    await setup_iperf3(hass, [HOST_1, HOST_2], manual=False)

    with patch.object(
        hass, "async_add_executor_job", wraps=hass.async_add_executor_job
    ) as add_executor_job:
        freezer.tick(DEFAULT_INTERVAL)
        async_fire_time_changed(hass)
        await blocking_run.async_wait_started(hass)
        # Give the other host the chance to enter an executor thread.
        await hass.async_add_executor_job(time.sleep, 0.2)
        assert len(_iperf3_jobs(add_executor_job)) == 1

        blocking_run.release.set()
        await hass.async_block_till_done(wait_background_tasks=True)

    assert sorted(_iperf3_jobs(add_executor_job)) == [HOST_1, HOST_2]


def _iperf3_jobs(add_executor_job: MagicMock) -> list[str]:
    """Return the hosts whose iperf3 jobs were submitted to the executor."""
    return [
        arg.__self__.host
        for call in add_executor_job.call_args_list
        for arg in call.args
        if isinstance(getattr(arg, "__self__", None), Iperf3Data)
    ]


def _fail_known(client: object) -> None:
    """Fail the test with an error the integration expects."""
    raise OSError("Connection refused")


def _fail_unexpected(client: object) -> None:
    """Fail the test with an error the integration doesn't expect."""
    raise KeyError("end")


def _parse_result(client: object) -> None:
    """Fail to parse the result while holding the client in this frame."""
    raise ValueError("Extra data")


def _fail_chained(client: object) -> None:
    """Fail the test with an unexpected error chained to another one."""
    try:
        _parse_result(client)
    except ValueError as err:
        raise KeyError("end") from err


@pytest.mark.parametrize(
    ("fail", "expectation"),
    [
        pytest.param(_fail_known, nullcontext, id="known_error"),
        pytest.param(
            _fail_unexpected,
            lambda: pytest.raises(KeyError),
            id="unexpected_error",
        ),
        pytest.param(
            _fail_chained,
            lambda: pytest.raises(KeyError),
            id="chained_error",
        ),
    ],
)
async def test_client_freed_before_next_test_after_error(
    hass: HomeAssistant,
    fail: Callable[[object], None],
    expectation: Callable[[], AbstractContextManager[object]],
) -> None:
    """Test that a client is freed before the next test starts after an error.

    Deleting an iperf3 client calls into libiperf. A client kept alive by a
    traceback, logged or raised to the caller, would be deleted later, while
    another host's test runs. Unexpected errors still fail the action.
    """
    alive = 0
    max_alive = 0

    class FakeClient:
        """iperf3 client whose test fails."""

        def __init__(self) -> None:
            nonlocal alive, max_alive
            alive += 1
            max_alive = max(max_alive, alive)

        def __del__(self) -> None:
            nonlocal alive
            alive -= 1

        def run(self) -> None:
            fail(self)

    with patch("homeassistant.components.iperf3.iperf3.Client", FakeClient):
        await setup_iperf3(hass, [HOST_1, HOST_2], manual=True)
        for host in (HOST_1, HOST_2):
            with expectation():
                await _speedtest(hass, host)

    assert max_alive == 1
    assert alive == 0


async def test_cancelled_speedtest_holds_lock_until_test_ends(
    hass: HomeAssistant, mock_client: AsyncMock, blocking_run: BlockingRun
) -> None:
    """Test that cancelling a speedtest caller doesn't cancel its update.

    Stopping a script that waits for the action cancels it, but its test keeps
    running in the executor thread, inside libiperf.
    """
    await setup_iperf3(hass, [HOST_1, HOST_2], manual=True)

    first = _speedtest(hass, HOST_1)
    await blocking_run.async_wait_started(hass)
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first

    # The first host's update still runs, so neither a new update of that host
    # nor the second host's update can start.
    again = _speedtest(hass, HOST_1)
    second = _speedtest(hass, HOST_2)
    await hass.async_add_executor_job(time.sleep, 0.2)
    assert mock_client.run.call_count == 1

    # Cancelling a waiting caller doesn't cancel the queued update either.
    second.cancel()
    with pytest.raises(asyncio.CancelledError):
        await second

    blocking_run.release.set()
    await again
    await hass.async_block_till_done(wait_background_tasks=True)
    # The sensors refresh in their own executor jobs after the update.
    await hass.async_block_till_done()

    assert blocking_run.max_running == 1
    # Download and upload of the first host twice, and of the second host.
    assert mock_client.run.call_count == 6
    assert hass.states.get(DOWNLOAD_ENTITY_ID_2).state == "200.0"


async def test_shutdown_holds_lock_until_test_ends(
    hass: HomeAssistant, mock_client: AsyncMock, blocking_run: BlockingRun
) -> None:
    """Test that stopping Home Assistant doesn't let another test start.

    Shutdown cancels the running update, but its test keeps running inside
    libiperf, and an automation on the stop event can still start an update.
    """
    await setup_iperf3(hass, [HOST_1, HOST_2], manual=True)
    stopping = asyncio.Event()

    @callback
    def update_on_stop(event: Event) -> None:
        _speedtest(hass, HOST_2)
        stopping.set()

    hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, update_on_stop)

    first = _speedtest(hass, HOST_1)
    await blocking_run.async_wait_started(hass)
    stop = asyncio.create_task(hass.async_stop())
    async with asyncio.timeout(5):
        await stopping.wait()
    await hass.async_add_executor_job(time.sleep, 0.2)
    assert mock_client.run.call_count == 1

    blocking_run.release.set()
    await stop

    # The caller returns once shutdown cancels its update, without an error.
    await first
    assert blocking_run.max_running == 1
    # Download and upload of both hosts.
    assert mock_client.run.call_count == 4


async def test_update_after_failing_to_schedule_test(
    hass: HomeAssistant, mock_client: AsyncMock
) -> None:
    """Test that a host can update again after its test failed to be scheduled."""
    await setup_iperf3(hass, [HOST_1, HOST_2], manual=True)

    with (
        patch.object(
            hass,
            "async_add_executor_job",
            side_effect=RuntimeError("cannot schedule new futures after shutdown"),
        ),
        pytest.raises(RuntimeError),
    ):
        await _speedtest(hass, HOST_1)

    async with asyncio.timeout(5):
        for host in (HOST_1, HOST_2):
            await _speedtest(hass, host)
    assert mock_client.run.call_count == 4


async def test_known_error_logged(
    hass: HomeAssistant, mock_client: AsyncMock, caplog: pytest.LogCaptureFixture
) -> None:
    """Test that a connection error is logged without a traceback."""
    await setup_iperf3(hass, [HOST_1], manual=True)
    mock_client.run.side_effect = OSError("Connection refused")

    await _speedtest(hass, HOST_1)
    await hass.async_block_till_done()

    assert "Iperf3 error: Connection refused" in caplog.text
    assert "Traceback" not in caplog.text
    assert hass.states.get(DOWNLOAD_ENTITY_ID_1).state == "unknown"


async def test_scheduled_update_skipped_while_previous_update_runs(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_client: AsyncMock,
    blocking_run: BlockingRun,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test that the scan interval skips a host whose update hasn't finished.

    The skip is logged once while updates keep falling behind, e.g. because the
    scan interval is shorter than the tests take, and again after a later stall.
    """
    warning = f"Scheduled updates of {HOST_1} are falling behind"
    await setup_iperf3(hass, [HOST_1], manual=False)

    async def tick() -> None:
        freezer.tick(DEFAULT_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    async def finish() -> None:
        blocking_run.release.set()
        await hass.async_block_till_done(wait_background_tasks=True)
        blocking_run.started.clear()
        blocking_run.release.clear()

    async def stall_and_skip() -> None:
        """Start an update that blocks, then fire two more intervals."""
        await tick()
        await blocking_run.async_wait_started(hass)
        await tick()
        await tick()
        await finish()

    await stall_and_skip()
    assert caplog.text.count(warning) == 1
    # Download and upload of the first update only.
    assert mock_client.run.call_count == 2

    # Falling behind again right away isn't logged again.
    await stall_and_skip()
    assert caplog.text.count(warning) == 1
    assert mock_client.run.call_count == 4

    # After an update that kept up, a later stall is reported again.
    blocking_run.release.set()
    await tick()
    await finish()
    await stall_and_skip()
    assert caplog.text.count(warning) == 2
    assert mock_client.run.call_count == 8


async def test_speedtest_during_update_tests_again(
    hass: HomeAssistant, mock_client: AsyncMock, blocking_run: BlockingRun
) -> None:
    """Test that a speedtest during a host's update tests that host again after it.

    The running update may have measured before the call, e.g. before a network
    change. Calls made while the next update waits share that update.
    """
    await setup_iperf3(hass, [HOST_1], manual=True)

    first = _speedtest(hass, HOST_1)
    await blocking_run.async_wait_started(hass)
    second = _speedtest(hass, HOST_1)
    third = _speedtest(hass, HOST_1)
    await hass.async_add_executor_job(time.sleep, 0.2)
    assert mock_client.run.call_count == 1
    assert not second.done()

    blocking_run.release.set()
    await asyncio.gather(first, second, third)
    # The sensors refresh in their own executor jobs after the update.
    await hass.async_block_till_done()

    assert blocking_run.max_running == 1
    # Download and upload of the first update and of the shared second one.
    assert mock_client.run.call_count == 4
    assert hass.states.get(DOWNLOAD_ENTITY_ID_1).state == "200.0"


async def test_speedtest_without_host_tests_every_host(
    hass: HomeAssistant, mock_client: AsyncMock
) -> None:
    """Test that a speedtest without a host tests every host, one at a time."""
    run = mock_client.run.side_effect = BlockingRun(hold=0.1)
    await setup_iperf3(hass, [HOST_1, HOST_2], manual=True)

    await hass.services.async_call(DOMAIN, "speedtest", {}, blocking=True)
    # The sensors refresh in their own executor jobs after the update.
    await hass.async_block_till_done()

    assert run.max_running == 1
    # A download and an upload test for each host.
    assert mock_client.run.call_count == 4
    assert hass.states.get(DOWNLOAD_ENTITY_ID_1).state == "200.0"
    assert hass.states.get(UPLOAD_ENTITY_ID_1).state == "100.0"
    assert hass.states.get(DOWNLOAD_ENTITY_ID_2).state == "200.0"
    assert hass.states.get(UPLOAD_ENTITY_ID_2).state == "100.0"


async def test_speedtest_fails_without_waiting_for_other_hosts(
    hass: HomeAssistant, mock_client: AsyncMock, blocking_run: BlockingRun
) -> None:
    """Test that a host's unexpected error fails the action while others still run."""
    await setup_iperf3(hass, [HOST_1, HOST_2], manual=True)

    def fail_first_test() -> None:
        mock_client.run.side_effect = blocking_run
        raise KeyError("end")

    mock_client.run.side_effect = fail_first_test

    async with asyncio.timeout(3):
        with pytest.raises(KeyError):
            await hass.services.async_call(DOMAIN, "speedtest", {}, blocking=True)

    blocking_run.release.set()
    await hass.async_block_till_done(wait_background_tasks=True)

    assert mock_client.run.call_count == 3
    assert hass.states.get(DOWNLOAD_ENTITY_ID_2).state == "200.0"
    assert hass.states.get(UPLOAD_ENTITY_ID_2).state == "100.0"


async def test_speedtest_with_unknown_host_tests_nothing(
    hass: HomeAssistant, mock_client: AsyncMock
) -> None:
    """Test that a speedtest for a host without a config entry does nothing."""
    await setup_iperf3(hass, [HOST_1], manual=True)

    await _speedtest(hass, HOST_2)

    mock_client.run.assert_not_called()


async def test_cancelled_speedtest_without_host_tests_every_host(
    hass: HomeAssistant, mock_client: AsyncMock, blocking_run: BlockingRun
) -> None:
    """Test that cancelling a speedtest without a host still tests every host.

    Stopping a script that waits for the action cancels it while the first
    host's test runs, before the other hosts' turn.
    """
    await setup_iperf3(hass, [HOST_1, HOST_2], manual=True)

    call = hass.async_create_task(
        hass.services.async_call(DOMAIN, "speedtest", {}, blocking=True)
    )
    await blocking_run.async_wait_started(hass)
    call.cancel()
    with pytest.raises(asyncio.CancelledError):
        await call

    blocking_run.release.set()
    await hass.async_block_till_done(wait_background_tasks=True)
    # The sensors refresh in their own executor jobs after the update.
    await hass.async_block_till_done()

    assert blocking_run.max_running == 1
    # A download and an upload test for each host.
    assert mock_client.run.call_count == 4
    assert hass.states.get(DOWNLOAD_ENTITY_ID_1).state == "200.0"
    assert hass.states.get(UPLOAD_ENTITY_ID_1).state == "100.0"
    assert hass.states.get(DOWNLOAD_ENTITY_ID_2).state == "200.0"
    assert hass.states.get(UPLOAD_ENTITY_ID_2).state == "100.0"


async def test_unload_holds_lock_until_test_ends(
    hass: HomeAssistant, mock_client: AsyncMock, blocking_run: BlockingRun
) -> None:
    """Test that unloading a host whose test runs doesn't let another test start.

    Unloading cancels the host's update, but its test keeps running inside
    libiperf.
    """
    entry_1, _ = await setup_iperf3(hass, [HOST_1, HOST_2], manual=True)

    with patch.object(
        hass, "async_add_executor_job", wraps=hass.async_add_executor_job
    ) as add_executor_job:
        first = _speedtest(hass, HOST_1)
        await blocking_run.async_wait_started(hass)
        # Queued behind the running test, so unloading cancels it before it starts.
        again = _speedtest(hass, HOST_1)
        await hass.async_add_executor_job(time.sleep, 0.2)
        assert await hass.config_entries.async_unload(entry_1.entry_id)
        # The callers return once their updates are cancelled, without an error.
        await first
        await again

        second = _speedtest(hass, HOST_2)
        await hass.async_add_executor_job(time.sleep, 0.2)
        assert mock_client.run.call_count == 1
        # The other host waits in the event loop, not in an executor thread.
        assert _iperf3_jobs(add_executor_job) == [HOST_1]

        blocking_run.release.set()
        await second

    assert blocking_run.max_running == 1
    # Download and upload of both hosts, and none of the cancelled update.
    assert mock_client.run.call_count == 4


async def test_unload_during_failing_test_logs_nothing(
    hass: HomeAssistant, mock_client: AsyncMock, caplog: pytest.LogCaptureFixture
) -> None:
    """Test that a test failing after its entry unloaded isn't logged as unhandled.

    Nothing awaits the result anymore once the update is cancelled.
    """
    started = threading.Event()
    release = threading.Event()

    def fail_after_release() -> None:
        started.set()
        release.wait(5)
        raise KeyError("end")

    mock_client.run.side_effect = fail_after_release
    (entry,) = await setup_iperf3(hass, [HOST_1], manual=True)

    speedtest = _speedtest(hass, HOST_1)
    assert await hass.async_add_executor_job(started.wait, 5)
    assert await hass.config_entries.async_unload(entry.entry_id)
    await speedtest

    release.set()
    await hass.async_block_till_done(wait_background_tasks=True)
    # An unretrieved error is only logged once the job is collected.
    gc.collect()

    assert not [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR]


async def test_config_flow_waits_for_running_test(
    hass: HomeAssistant, mock_client: AsyncMock, blocking_run: BlockingRun
) -> None:
    """Test that the config flow's connection test waits for a host's test."""
    await setup_iperf3(hass, [HOST_1], manual=True)

    first = _speedtest(hass, HOST_1)
    await blocking_run.async_wait_started(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    configure = hass.async_create_task(
        hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: HOST_2, CONF_PORT: DEFAULT_PORT}
        )
    )
    await hass.async_add_executor_job(time.sleep, 0.2)
    assert mock_client.run.call_count == 1

    blocking_run.release.set()
    await first
    result = await configure

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert blocking_run.max_running == 1
    # Download and upload of the host, then the connection test.
    assert mock_client.run.call_count == 3


async def test_cancelled_config_flow_holds_lock_until_test_ends(
    hass: HomeAssistant, mock_client: AsyncMock, blocking_run: BlockingRun
) -> None:
    """Test that cancelling a config flow mid-test doesn't let another test start.

    The connection test keeps running inside libiperf, so the next test has to
    keep waiting in the event loop, not in an executor thread.
    """
    await setup_iperf3(hass, [HOST_1], manual=True)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    configure = hass.async_create_task(
        hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: HOST_2, CONF_PORT: DEFAULT_PORT}
        )
    )
    await blocking_run.async_wait_started(hass)
    configure.cancel()
    with pytest.raises(asyncio.CancelledError):
        await configure

    with patch.object(
        hass, "async_add_executor_job", wraps=hass.async_add_executor_job
    ) as add_executor_job:
        speedtest = _speedtest(hass, HOST_1)
        await hass.async_add_executor_job(time.sleep, 0.2)
        assert mock_client.run.call_count == 1
        assert _iperf3_jobs(add_executor_job) == []

        blocking_run.release.set()
        await speedtest

    assert _iperf3_jobs(add_executor_job) == [HOST_1]
    assert blocking_run.max_running == 1
    # The connection test, then download and upload of the host.
    assert mock_client.run.call_count == 3


async def test_config_flow_frees_client_after_error(hass: HomeAssistant) -> None:
    """Test that the config flow frees its client after an unexpected error.

    The logged traceback would otherwise keep the client alive, and deleting it
    calls into libiperf, past the end of the connection test.
    """
    alive = 0

    class FakeClient:
        """iperf3 client whose test fails unexpectedly."""

        def __init__(self) -> None:
            nonlocal alive
            alive += 1

        def __del__(self) -> None:
            nonlocal alive
            alive -= 1

        def run(self) -> None:
            raise KeyError("end")

    with patch("homeassistant.components.iperf3.config_flow.Client", FakeClient):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_USER}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: HOST_1, CONF_PORT: DEFAULT_PORT}
        )

    assert result["errors"] == {"base": "unknown"}
    assert alive == 0
