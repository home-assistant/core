"""Tests for the go2rtc server."""

import asyncio
from collections.abc import Generator
from dataclasses import dataclass, field
import logging
import os
from pathlib import Path
import subprocess
import threading
from typing import Any
from unittest.mock import ANY, DEFAULT, AsyncMock, MagicMock, Mock, patch

import pytest
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.go2rtc.server import Server, _remove_config_file
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util.file import write_utf8_file

TEST_BINARY = "/bin/go2rtc"


@pytest.fixture
def enable_ui() -> bool:
    """Fixture to enable the UI."""
    return False


@pytest.fixture
def username() -> str:
    """Fixture to provide a username."""
    return "user"


@pytest.fixture
def password() -> str:
    """Fixture to provide a password."""
    return "pass"


@pytest.fixture
def mock_session() -> AsyncMock:
    """Fixture to provide a mock ClientSession."""
    return AsyncMock()


@pytest.fixture
def server(
    hass: HomeAssistant,
    mock_session: AsyncMock,
    enable_ui: bool,
    username: str,
    password: str,
    server_dir: Path,
) -> Generator[Server]:
    """Fixture to initialize the Server."""
    with patch(
        "homeassistant.components.go2rtc.server.get_go2rtc_unix_socket_path",
        return_value="/test/path/go2rtc.sock",
    ):
        yield Server(
            hass,
            binary=TEST_BINARY,
            session=mock_session,
            enable_ui=enable_ui,
            username=username,
            password=password,
            working_dir=str(server_dir),
        )


@pytest.fixture
def mock_remove_config_file() -> Generator[Mock]:
    """Fixture to mock removing the config file."""
    with patch("homeassistant.components.go2rtc.server.os.remove") as mock_remove:
        yield mock_remove


@pytest.fixture
def mock_write_config_file(mock_remove_config_file: Mock) -> Generator[Mock]:
    """Fixture to mock writing the config file, and removing it."""
    with patch(
        "homeassistant.components.go2rtc.server.write_utf8_file"
    ) as mock_write_config_file:
        yield mock_write_config_file


@dataclass
class BlockedConfigWrite:
    """Config write that blocks until it is resumed, or times out."""

    timeout: float = 5
    writing: threading.Event = field(default_factory=threading.Event)
    resume: threading.Event = field(default_factory=threading.Event)
    written: threading.Event = field(default_factory=threading.Event)

    def write(self, *args: Any, **kwargs: Any) -> None:
        """Write the config file once resumed."""
        self.writing.set()
        self.resume.wait(self.timeout)
        write_utf8_file(*args, **kwargs)
        self.written.set()


@pytest.fixture
def blocked_config_write() -> Generator[BlockedConfigWrite]:
    """Fixture to block writing the config file in the executor."""
    blocked = BlockedConfigWrite()
    with patch(
        "homeassistant.components.go2rtc.server.write_utf8_file", new=blocked.write
    ):
        yield blocked


@pytest.fixture
def validating(rest_client: AsyncMock) -> asyncio.Event:
    """Fixture to hang the version check, with an event set once it is called."""
    event = asyncio.Event()

    async def validate_server_version() -> None:
        event.set()
        await asyncio.Event().wait()

    rest_client.validate_server_version.side_effect = validate_server_version
    return event


@pytest.fixture
def config_file(server_dir: Path) -> str:
    """Fixture to provide the path of the config file."""
    return str(server_dir / "go2rtc.yaml")


def _assert_server_output_logged(
    server_stdout: list[str],
    caplog: pytest.LogCaptureFixture,
    loglevel: int,
    expect_logged: bool,
) -> None:
    """Check server stdout was logged."""
    for entry in server_stdout:
        assert (
            (
                "homeassistant.components.go2rtc.server",
                loglevel,
                entry,
            )
            in caplog.record_tuples
        ) is expect_logged


def assert_server_output_logged(
    server_stdout: list[str],
    caplog: pytest.LogCaptureFixture,
    loglevel: int,
) -> None:
    """Check server stdout was logged."""
    _assert_server_output_logged(server_stdout, caplog, loglevel, True)


def assert_server_output_not_logged(
    server_stdout: list[str],
    caplog: pytest.LogCaptureFixture,
    loglevel: int,
) -> None:
    """Check server stdout was logged."""
    _assert_server_output_logged(server_stdout, caplog, loglevel, False)


def assert_server_log_logged(
    server_stdout: list[str], caplog: pytest.LogCaptureFixture, message: str
) -> None:
    """Check buffered server stdout was logged in one entry after a message."""
    assert (
        "homeassistant.components.go2rtc.server",
        logging.WARNING,
        "\n".join([message, *server_stdout]),
    ) in caplog.record_tuples


def _watch_spawn(mock_create_subprocess: AsyncMock) -> asyncio.Event:
    """Return an event that is set when the next go2rtc process is spawned."""
    spawned = asyncio.Event()

    def _spawn(*args: Any, **kwargs: Any) -> Any:
        spawned.set()
        return DEFAULT

    mock_create_subprocess.side_effect = _spawn
    return spawned


async def _wait_for_respawn(spawned: asyncio.Event) -> None:
    """Wait for the watchdog, which runs outside the tasks Home Assistant tracks."""
    async with asyncio.timeout(5):
        await spawned.wait()


@pytest.mark.parametrize(
    ("enable_ui", "username", "password"),
    [
        (True, "user", "pass"),
        (
            False,
            "d2a0b844f4cdbe773702176c47c9a675eb0c56a0779b8f880cdb3b492ed3b1c1",
            "bc495d266a32e66ba69b9c72546e00101e04fb573f1bd08863fe4ad1aac02949",
        ),
    ],
)
@pytest.mark.usefixtures("rest_client")
async def test_server_run_success(
    mock_create_subprocess: AsyncMock,
    server_stdout: list[str],
    server: Server,
    caplog: pytest.LogCaptureFixture,
    mock_write_config_file: Mock,
    mock_remove_config_file: Mock,
    config_file: str,
    snapshot: SnapshotAssertion,
) -> None:
    """Test that the server runs successfully."""
    await server.start()

    # Check that Popen was called with the right arguments
    mock_create_subprocess.assert_called_once_with(
        TEST_BINARY,
        "-c",
        config_file,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        close_fds=False,
    )

    # Verify that the config file was written, only readable by its owner
    mock_write_config_file.assert_called_once_with(config_file, ANY, private=True)
    assert mock_write_config_file.call_args[0][1] == snapshot()

    # Verify go2rtc binary stdout was logged with debug level
    assert_server_output_logged(server_stdout, caplog, logging.DEBUG)

    mock_remove_config_file.assert_not_called()
    await server.stop()
    mock_create_subprocess.return_value.terminate.assert_called_once()
    # The config file is removed, as go2rtc also writes stream sources to it
    mock_remove_config_file.assert_called_once_with(config_file)

    # Verify go2rtc binary stdout was not logged with warning level
    assert_server_output_not_logged(server_stdout, caplog, logging.WARNING)


@pytest.mark.usefixtures(
    "mock_create_subprocess", "mock_write_config_file", "rest_client"
)
async def test_server_config_file_already_removed(
    server: Server, mock_remove_config_file: Mock, config_file: str
) -> None:
    """Test stopping the server when the config file is already gone."""
    mock_remove_config_file.side_effect = FileNotFoundError
    await server.start()
    await server.stop()
    mock_remove_config_file.assert_called_once_with(config_file)


@pytest.mark.usefixtures("mock_write_config_file")
async def test_server_timeout_on_stop(
    mock_create_subprocess: MagicMock, rest_client: AsyncMock, server: Server
) -> None:
    """Test server run where the process takes too long to terminate."""
    # Start server thread
    await server.start()

    async def sleep() -> None:
        await asyncio.sleep(1)

    # Simulate timeout
    mock_create_subprocess.return_value.wait.side_effect = sleep

    with patch("homeassistant.components.go2rtc.server._TERMINATE_TIMEOUT", new=0.1):
        await server.stop()

    # Ensure terminate and kill were called due to timeout
    mock_create_subprocess.return_value.terminate.assert_called_once()
    mock_create_subprocess.return_value.kill.assert_called_once()


@pytest.mark.usefixtures("rest_client", "mock_write_config_file")
async def test_server_waits_for_process_after_kill(
    mock_create_subprocess: MagicMock, server: Server
) -> None:
    """Test the server waits for the process to exit after killing it."""
    await server.start()
    process = mock_create_subprocess.return_value
    killed = asyncio.Event()
    process.kill.side_effect = killed.set
    process.wait.side_effect = killed.wait

    with patch("homeassistant.components.go2rtc.server._TERMINATE_TIMEOUT", new=0.1):
        await server.stop()

    process.kill.assert_called_once()
    assert process.wait.await_count == 2


@pytest.mark.usefixtures("rest_client", "mock_write_config_file")
async def test_server_stop_when_killed_process_cannot_be_waited_for(
    mock_create_subprocess: MagicMock,
    server: Server,
    mock_remove_config_file: Mock,
    config_file: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test the server is stopped when waiting for the killed process hangs."""
    await server.start()
    process = mock_create_subprocess.return_value
    process.wait.side_effect = asyncio.Event().wait

    with patch("homeassistant.components.go2rtc.server._TERMINATE_TIMEOUT", new=0.1):
        await server.stop()

    process.kill.assert_called_once()
    assert "Could not wait for the killed go2rtc server" in caplog.text
    mock_remove_config_file.assert_called_once_with(config_file)


@pytest.mark.usefixtures("rest_client", "mock_write_config_file")
async def test_server_stop_cancelled_is_completed_by_next_stop(
    mock_create_subprocess: MagicMock,
    server: Server,
    mock_remove_config_file: Mock,
    config_file: str,
) -> None:
    """Test a stop that is cancelled while waiting kills the process.

    It is completed by the next stop.
    """
    await server.start()
    process = mock_create_subprocess.return_value
    exited = asyncio.Event()
    waiting = asyncio.Event()

    async def wait() -> None:
        waiting.set()
        await exited.wait()

    process.wait.side_effect = wait

    stop = asyncio.create_task(server.stop())
    await waiting.wait()
    stop.cancel()
    with pytest.raises(asyncio.CancelledError):
        await stop
    # Killed, as the stop may not be completed
    process.kill.assert_called_once()
    mock_remove_config_file.assert_not_called()

    exited.set()
    await server.stop()
    assert process.terminate.call_count == 2
    mock_remove_config_file.assert_called_once_with(config_file)


@pytest.mark.usefixtures(
    "rest_client", "mock_create_subprocess", "mock_write_config_file"
)
async def test_server_retries_failed_config_removal(
    server: Server, mock_remove_config_file: Mock
) -> None:
    """Test a config file that could not be removed is removed by the next stop."""
    await server.start()
    mock_remove_config_file.side_effect = [PermissionError, None]

    with pytest.raises(PermissionError):
        await server.stop()
    await server.stop()

    assert mock_remove_config_file.call_count == 2


@pytest.mark.usefixtures("rest_client", "mock_create_subprocess")
async def test_server_start_cancelled_while_writing_config(
    hass: HomeAssistant,
    server: Server,
    config_file: str,
    blocked_config_write: BlockedConfigWrite,
) -> None:
    """Test no config is left behind when start is cancelled while writing it."""
    start = asyncio.create_task(server.start())
    assert await hass.async_add_executor_job(blocked_config_write.writing.wait, 5)
    start.cancel()
    blocked_config_write.resume.set()
    with pytest.raises(asyncio.CancelledError):
        await start

    assert await hass.async_add_executor_job(blocked_config_write.written.wait, 5)
    assert not os.path.exists(config_file)


@pytest.mark.usefixtures("rest_client", "mock_create_subprocess")
async def test_server_start_cancelled_again_while_writing_config(
    hass: HomeAssistant,
    server: Server,
    config_file: str,
    blocked_config_write: BlockedConfigWrite,
) -> None:
    """Test start waits for the config to be written when it is cancelled again."""
    start = asyncio.create_task(server.start())
    assert await hass.async_add_executor_job(blocked_config_write.writing.wait, 5)
    start.cancel()
    # Let the cleanup start waiting for the write, then cancel that as well
    await asyncio.sleep(0)
    start.cancel()
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    # The write is still blocked, so the start must still be waiting for it
    assert not start.done()
    blocked_config_write.resume.set()
    with pytest.raises(asyncio.CancelledError):
        await start

    assert not os.path.exists(config_file)


@pytest.mark.usefixtures("rest_client", "mock_create_subprocess")
async def test_server_start_waits_for_config_write_when_cleanup_cancelled(
    hass: HomeAssistant, server: Server, blocked_config_write: BlockedConfigWrite
) -> None:
    """Test a start whose cleanup is cancelled still waits for the config write.

    A second SIGINT during shutdown cancels the start and its cleanup, and the
    working directory is removed once the start returns.
    """
    before = asyncio.all_tasks()
    start = asyncio.create_task(server.start())
    assert await hass.async_add_executor_job(blocked_config_write.writing.wait, 5)
    start.cancel()
    # Let the cleanup start waiting for the write
    await asyncio.sleep(0)
    tasks = asyncio.all_tasks() - before
    assert len(tasks) == 2
    for task in tasks:
        task.cancel()
    for _ in range(3):
        await asyncio.sleep(0)
    # The write is still blocked, so the start must still be waiting for
    # it, also when cancelled again
    assert not start.done()
    start.cancel()
    for _ in range(3):
        await asyncio.sleep(0)
    assert not start.done()
    blocked_config_write.resume.set()
    with pytest.raises(asyncio.CancelledError):
        await start


@pytest.mark.usefixtures("rest_client", "mock_create_subprocess")
async def test_server_start_cancelled_again_while_removing_config(
    hass: HomeAssistant,
    server: Server,
    config_file: str,
    blocked_config_write: BlockedConfigWrite,
) -> None:
    """Test the config is removed when the cleanup of a cancelled start is cancelled."""
    removing = threading.Event()
    resume_removing = threading.Event()
    removed = threading.Event()

    def remove_config_file(config_file: str) -> None:
        removing.set()
        resume_removing.wait(5)
        _remove_config_file(config_file)
        removed.set()

    # Not a mock, so it runs in the executor
    with patch(
        "homeassistant.components.go2rtc.server._remove_config_file",
        new=remove_config_file,
    ):
        start = asyncio.create_task(server.start())
        assert await hass.async_add_executor_job(blocked_config_write.writing.wait, 5)
        start.cancel()
        blocked_config_write.resume.set()
        assert await hass.async_add_executor_job(removing.wait, 5)
        assert os.path.exists(config_file)
        start.cancel()
        resume_removing.set()
        with pytest.raises(asyncio.CancelledError):
            await start
        assert await hass.async_add_executor_job(removed.wait, 5)

    assert not os.path.exists(config_file)


@pytest.mark.usefixtures("rest_client", "mock_create_subprocess")
async def test_server_start_cancelled_on_shutdown_while_writing_config(
    hass: HomeAssistant,
    server: Server,
    config_file: str,
    blocked_config_write: BlockedConfigWrite,
) -> None:
    """Test no config is left behind when shutdown cancels a start writing it."""
    executor_jobs: list[asyncio.Future] = []
    async_add_executor_job = hass.async_add_executor_job
    # A cleanup that doesn't wait for the write removes the file first.
    # Otherwise the removal waits for the write, so the write must time out.
    blocked_config_write.timeout = 0.1

    def remove_config_file(config_file: str) -> None:
        _remove_config_file(config_file)
        blocked_config_write.resume.set()

    def add_executor_job(*args: Any) -> asyncio.Future:
        executor_jobs.append(job := async_add_executor_job(*args))
        return job

    # Not a mock, so it runs in the executor
    with (
        patch(
            "homeassistant.components.go2rtc.server._remove_config_file",
            new=remove_config_file,
        ),
        patch.object(hass, "async_add_executor_job", new=add_executor_job),
    ):
        start = asyncio.create_task(server.start())
        assert await async_add_executor_job(blocked_config_write.writing.wait, 5)
        # Shutdown cancels the background executor jobs, then the server
        for job in executor_jobs:
            job.cancel()
        start.cancel()
        with pytest.raises(asyncio.CancelledError):
            await start

    assert await async_add_executor_job(blocked_config_write.written.wait, 5)
    assert not os.path.exists(config_file)


@pytest.mark.usefixtures("mock_create_subprocess")
async def test_server_start_error_cleanup_on_shutdown_removes_config(
    hass: HomeAssistant, rest_client: AsyncMock, server: Server, config_file: str
) -> None:
    """Test the config is removed when shutdown cancels the cleanup's jobs."""
    rest_client.validate_server_version.side_effect = Exception("unsupported")

    def add_executor_job(*args: Any) -> asyncio.Future:
        # Shutdown cancels a background executor job before it runs
        job = hass.loop.create_future()
        job.cancel()
        return job

    with (
        patch.object(hass, "async_add_executor_job", new=add_executor_job),
        pytest.raises(Exception, match="unsupported"),
    ):
        await server.start()

    assert not os.path.exists(config_file)


@pytest.mark.usefixtures("mock_write_config_file")
async def test_server_start_cleanup_cancelled_while_stopping_server(
    mock_create_subprocess: MagicMock,
    validating: asyncio.Event,
    server: Server,
    mock_remove_config_file: Mock,
    config_file: str,
) -> None:
    """Test the cleanup of a cancelled start completes when cancelled again."""
    stopping = asyncio.Event()
    exited = asyncio.Event()

    async def wait() -> None:
        stopping.set()
        await exited.wait()

    process = mock_create_subprocess.return_value
    process.wait.side_effect = wait

    start = asyncio.create_task(server.start())
    await validating.wait()
    start.cancel()
    await stopping.wait()
    start.cancel()
    exited.set()
    with pytest.raises(asyncio.CancelledError):
        await start

    process.terminate.assert_called_once()
    mock_remove_config_file.assert_called_once_with(config_file)


@pytest.mark.parametrize("ticks", range(1, 4))
@pytest.mark.usefixtures("mock_write_config_file")
async def test_server_start_cleanup_cancelled_kills_server(
    mock_create_subprocess: MagicMock,
    validating: asyncio.Event,
    server: Server,
    ticks: int,
) -> None:
    """Test the server is killed when the cleanup of a cancelled start is cancelled.

    A second SIGINT during shutdown cancels every task, also the cleanup, so
    the cleanup is cancelled at several points.
    """
    exited = asyncio.Event()

    async def wait() -> None:
        await exited.wait()

    process = mock_create_subprocess.return_value
    process.wait.side_effect = wait

    before = asyncio.all_tasks()
    start = asyncio.create_task(server.start())
    await validating.wait()
    start.cancel()
    for _ in range(ticks):
        await asyncio.sleep(0)
    tasks = asyncio.all_tasks() - before
    for task in tasks:
        task.cancel()
    try:
        await asyncio.wait(tasks, timeout=5)

        assert start.cancelled()
        process.kill.assert_called()
    finally:
        exited.set()


@pytest.mark.usefixtures("rest_client", "mock_write_config_file")
async def test_server_respawned_after_restart(
    mock_create_subprocess: MagicMock, server_stdout: list[str], server: Server
) -> None:
    """Test the watchdog respawns the server again after a stop and a start."""
    await server.start()
    await server.stop()

    process = mock_create_subprocess.return_value
    process.stdout.__aiter__.return_value = iter(
        [f"{entry}\n".encode() for entry in server_stdout]
    )
    exited = asyncio.Event()
    process.wait.side_effect = exited.wait
    with patch("homeassistant.components.go2rtc.server._RESPAWN_COOLDOWN", 0):
        await server.start()
        spawned = _watch_spawn(mock_create_subprocess)
        exited.set()
        await _wait_for_respawn(spawned)
        await server.stop()


@pytest.mark.usefixtures("rest_client", "mock_write_config_file")
@patch("homeassistant.components.go2rtc.server._RESPAWN_COOLDOWN", 0)
async def test_server_respawned_when_config_cannot_be_removed(
    mock_create_subprocess: MagicMock, server: Server, mock_remove_config_file: Mock
) -> None:
    """Test the watchdog respawns the server when removing the config keeps failing."""
    exited = asyncio.Event()
    mock_create_subprocess.return_value.wait.side_effect = exited.wait
    await server.start()
    spawned = _watch_spawn(mock_create_subprocess)
    mock_remove_config_file.side_effect = PermissionError

    exited.set()
    try:
        await _wait_for_respawn(spawned)
    finally:
        mock_remove_config_file.side_effect = None
        await server.stop()


@pytest.mark.usefixtures("mock_write_config_file")
async def test_server_start_error_cleanup_cancelled_raises_cancellation(
    mock_create_subprocess: MagicMock,
    rest_client: AsyncMock,
    server: Server,
    mock_remove_config_file: Mock,
    config_file: str,
) -> None:
    """Test a cancellation during the cleanup of a failed start is not lost."""
    stopping = asyncio.Event()
    exited = asyncio.Event()

    async def wait() -> None:
        stopping.set()
        await exited.wait()

    rest_client.validate_server_version.side_effect = Exception("unsupported")
    mock_create_subprocess.return_value.wait.side_effect = wait

    start = asyncio.create_task(server.start())
    await stopping.wait()
    start.cancel()
    exited.set()
    with pytest.raises(asyncio.CancelledError):
        await start

    mock_remove_config_file.assert_called_once_with(config_file)


@pytest.mark.usefixtures("mock_write_config_file")
async def test_server_start_cancelled_stops_server(
    mock_create_subprocess: MagicMock,
    validating: asyncio.Event,
    server: Server,
    mock_remove_config_file: Mock,
    config_file: str,
) -> None:
    """Test the server is stopped and its config removed when start is cancelled."""
    start = asyncio.create_task(server.start())
    await validating.wait()
    start.cancel()
    with pytest.raises(asyncio.CancelledError):
        await start

    mock_create_subprocess.return_value.terminate.assert_called_once()
    mock_remove_config_file.assert_called_once_with(config_file)


@pytest.mark.usefixtures("mock_write_config_file")
async def test_server_start_cancelled_kills_server(
    mock_create_subprocess: MagicMock,
    validating: asyncio.Event,
    server: Server,
    mock_remove_config_file: Mock,
    config_file: str,
) -> None:
    """Test a cancelled start kills the server without a grace period.

    The final shutdown waits only briefly for the cancelled tasks, so a server
    that ignores the termination must not hold up removing the config.
    """
    exited = asyncio.Event()
    process = mock_create_subprocess.return_value
    process.wait.side_effect = exited.wait
    process.kill.side_effect = exited.set

    start = asyncio.create_task(server.start())
    await validating.wait()
    start.cancel()
    with pytest.raises(asyncio.CancelledError):
        async with asyncio.timeout(1):
            await start

    process.kill.assert_called_once()
    mock_remove_config_file.assert_called_once_with(config_file)


@pytest.mark.usefixtures("mock_write_config_file")
async def test_server_start_cancelled_waits_briefly_for_server(
    mock_create_subprocess: MagicMock,
    validating: asyncio.Event,
    server: Server,
    mock_remove_config_file: Mock,
    config_file: str,
) -> None:
    """Test a cancelled start doesn't wait long for a server that doesn't exit.

    Before Python 3.14.7, waiting for the killed server can block on a full
    output pipe, so a cancelled start waits only briefly and still removes the
    config within the final shutdown.
    """
    process = mock_create_subprocess.return_value
    process.wait.side_effect = asyncio.Event().wait

    with patch(
        "homeassistant.components.go2rtc.server._CANCELLED_START_TERMINATE_TIMEOUT",
        0.01,
    ):
        start = asyncio.create_task(server.start())
        await validating.wait()
        start.cancel()
        with pytest.raises(asyncio.CancelledError):
            async with asyncio.timeout(1):
                await start

    mock_remove_config_file.assert_called_once_with(config_file)


@pytest.mark.usefixtures("mock_write_config_file")
async def test_server_start_error_waits_for_graceful_stop(
    mock_create_subprocess: MagicMock,
    rest_client: AsyncMock,
    server: Server,
) -> None:
    """Test a failed start that isn't cancelled keeps the full termination wait."""
    rest_client.validate_server_version.side_effect = Exception("unsupported")
    process = mock_create_subprocess.return_value

    async def wait() -> None:
        await asyncio.sleep(0.1)

    process.wait.side_effect = wait

    with (
        patch(
            "homeassistant.components.go2rtc.server._CANCELLED_START_TERMINATE_TIMEOUT",
            0.01,
        ),
        pytest.raises(Exception, match="unsupported"),
    ):
        await server.start()

    process.terminate.assert_called_once()
    process.kill.assert_not_called()


@pytest.mark.usefixtures("mock_create_subprocess", "mock_write_config_file")
async def test_server_start_cancelled_cleanup_error_keeps_cancellation(
    validating: asyncio.Event,
    server: Server,
    mock_remove_config_file: Mock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a failed cleanup of a cancelled start doesn't hide the cancellation."""
    mock_remove_config_file.side_effect = PermissionError

    start = asyncio.create_task(server.start())
    await validating.wait()
    start.cancel()
    with pytest.raises(asyncio.CancelledError):
        await start

    assert "Could not clean up the go2rtc server" in caplog.text


@pytest.mark.usefixtures("mock_write_config_file")
async def test_server_start_subprocess_error_removes_config(
    mock_create_subprocess: MagicMock,
    rest_client: AsyncMock,
    server: Server,
    mock_remove_config_file: Mock,
    config_file: str,
) -> None:
    """Test the config is removed when the go2rtc process can't be started."""
    mock_create_subprocess.side_effect = OSError("go2rtc not found")

    with pytest.raises(OSError, match="go2rtc not found"):
        await server.start()

    mock_remove_config_file.assert_called_once_with(config_file)
    rest_client.validate_server_version.assert_not_called()


@pytest.mark.usefixtures("mock_write_config_file")
async def test_server_start_version_error_stops_server(
    mock_create_subprocess: MagicMock,
    rest_client: AsyncMock,
    server: Server,
    mock_remove_config_file: Mock,
    config_file: str,
) -> None:
    """Test the server is stopped and its config removed when validation fails."""
    rest_client.validate_server_version.side_effect = Exception("unsupported")

    with pytest.raises(Exception, match="unsupported"):
        await server.start()

    mock_create_subprocess.return_value.terminate.assert_called_once()
    mock_create_subprocess.return_value.kill.assert_not_called()
    mock_remove_config_file.assert_called_once_with(config_file)


@pytest.mark.parametrize(
    "server_stdout",
    [
        [
            "09:00:03.466 INF go2rtc"
            " platform=linux/amd64 revision=780f378 version=1.9.5",
            "09:00:03.466 INF config path=/tmp/go2rtc.yaml",
        ]
    ],
)
@pytest.mark.usefixtures("mock_write_config_file")
async def test_server_failed_to_start(
    mock_create_subprocess: MagicMock,
    server_stdout: list[str],
    server: Server,
    caplog: pytest.LogCaptureFixture,
    config_file: str,
) -> None:
    """Test server raises exception when expected log not received."""
    with (
        patch("homeassistant.components.go2rtc.server._SETUP_TIMEOUT", new=0.1),
        pytest.raises(HomeAssistantError, match="Go2rtc server didn't start correctly"),
    ):
        await server.start()

    # Verify go2rtc binary stdout was logged with debug and warning level
    assert_server_output_logged(server_stdout, caplog, logging.DEBUG)
    assert_server_log_logged(server_stdout, caplog, "Go2rtc server log:")

    assert (
        "homeassistant.components.go2rtc.server",
        logging.ERROR,
        "Go2rtc server didn't start correctly",
    ) in caplog.record_tuples

    # Check that Popen was called with the right arguments
    mock_create_subprocess.assert_called_once_with(
        TEST_BINARY,
        "-c",
        config_file,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        close_fds=False,
    )


@pytest.mark.parametrize(
    ("server_stdout", "expected_loglevel"),
    [
        (
            [
                "09:00:03.466 TRC [api] register path path=/",
                "09:00:03.466 DBG build vcs.time=2024-10-28T19:47:55Z version=go1.23.2",
                "09:00:03.466 INF go2rtc"
                " platform=linux/amd64 revision=780f378 version=1.9.5",
                "09:00:03.467 INF [api] listen addr=127.0.0.1:1984",
                "09:00:03.466 WRN warning message",
                "09:00:03.466 ERR [api] listen"
                ' error="listen tcp 127.0.0.1:11984:'
                ' bind: address already in use"',
                "09:00:03.466 FTL fatal message",
                "09:00:03.466 PNC panic message",
                "exit with signal: interrupt",  # Example of stderr write
            ],
            [
                logging.DEBUG,
                logging.DEBUG,
                logging.DEBUG,
                logging.DEBUG,
                logging.WARNING,
                logging.WARNING,
                logging.ERROR,
                logging.ERROR,
                logging.WARNING,
            ],
        )
    ],
)
@patch("homeassistant.components.go2rtc.server._RESPAWN_COOLDOWN", 0)
async def test_log_level_mapping(
    hass: HomeAssistant,
    mock_create_subprocess: MagicMock,
    server_stdout: list[str],
    rest_client: AsyncMock,
    server: Server,
    caplog: pytest.LogCaptureFixture,
    expected_loglevel: list[int],
) -> None:
    """Log level mapping."""
    evt = asyncio.Event()

    async def wait_event() -> None:
        await evt.wait()

    mock_create_subprocess.return_value.wait.side_effect = wait_event

    await server.start()
    spawned = _watch_spawn(mock_create_subprocess)

    await hass.async_block_till_done(wait_background_tasks=True)

    # Verify go2rtc binary stdout was logged with default level
    for i, entry in enumerate(server_stdout):
        assert (
            "homeassistant.components.go2rtc.server",
            expected_loglevel[i],
            entry,
        ) in caplog.record_tuples

    evt.set()
    await _wait_for_respawn(spawned)

    assert_server_log_logged(
        server_stdout, caplog, "Go2rtc unexpectedly stopped, server log:"
    )

    await server.stop()


@patch("homeassistant.components.go2rtc.server._RESPAWN_COOLDOWN", 0)
async def test_server_restart_process_exit(
    hass: HomeAssistant,
    mock_create_subprocess: AsyncMock,
    server_stdout: list[str],
    rest_client: AsyncMock,
    server: Server,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test that the server is restarted when it exits."""
    evt = asyncio.Event()

    async def wait_event() -> None:
        await evt.wait()

    mock_create_subprocess.return_value.wait.side_effect = wait_event

    await server.start()
    mock_create_subprocess.assert_awaited_once()
    mock_create_subprocess.reset_mock()
    spawned = _watch_spawn(mock_create_subprocess)

    await hass.async_block_till_done(wait_background_tasks=True)
    mock_create_subprocess.assert_not_awaited()

    # Verify go2rtc binary stdout was not yet logged with warning level
    assert_server_output_not_logged(server_stdout, caplog, logging.WARNING)

    evt.set()
    await _wait_for_respawn(spawned)
    mock_create_subprocess.assert_awaited_once()

    # Verify go2rtc binary stdout was logged with warning level
    assert_server_log_logged(
        server_stdout, caplog, "Go2rtc unexpectedly stopped, server log:"
    )

    await server.stop()


@pytest.mark.parametrize("ticks", range(5))
@pytest.mark.usefixtures("rest_client")
@patch("homeassistant.components.go2rtc.server._RESPAWN_COOLDOWN", 0)
async def test_server_not_restarted_when_stopped_as_process_exits(
    hass: HomeAssistant,
    mock_create_subprocess: AsyncMock,
    server: Server,
    ticks: int,
) -> None:
    """Test a stop as the process exits doesn't let the watchdog restart it.

    If the watchdog is cancelled just as a monitor raises, the cancellation is
    lost, so the stop is tried at several points. When tested, that was
    one tick after the process exits.
    """
    evt = asyncio.Event()

    async def wait_event() -> None:
        await evt.wait()

    mock_create_subprocess.return_value.wait.side_effect = wait_event

    await server.start()
    mock_create_subprocess.reset_mock()
    await hass.async_block_till_done(wait_background_tasks=True)

    evt.set()
    for _ in range(ticks):
        await asyncio.sleep(0)
    async with asyncio.timeout(5):
        await server.stop()

    mock_create_subprocess.assert_not_awaited()


@pytest.mark.usefixtures("rest_client", "mock_write_config_file")
@pytest.mark.parametrize("ticks", range(4))
async def test_server_not_restarted_when_cancelled_as_process_exits(
    hass: HomeAssistant,
    mock_create_subprocess: AsyncMock,
    server: Server,
    ticks: int,
) -> None:
    """Test the final cancellation of all tasks ends the watchdog.

    An interrupted startup cancels the watchdog without stopping the server. As
    when stopping, that is tried at several points as the process exits.
    """
    evt = asyncio.Event()

    async def wait_event() -> None:
        await evt.wait()

    mock_create_subprocess.return_value.wait.side_effect = wait_event

    before = asyncio.all_tasks()
    await server.start()
    mock_create_subprocess.reset_mock()
    await hass.async_block_till_done(wait_background_tasks=True)

    evt.set()
    for _ in range(ticks):
        await asyncio.sleep(0)
    tasks = asyncio.all_tasks() - before
    assert tasks
    for task in tasks:
        task.cancel()
    _, pending = await asyncio.wait(tasks, timeout=5)

    assert not pending
    mock_create_subprocess.assert_not_awaited()

    await server.stop()


@patch("homeassistant.components.go2rtc.server._RESPAWN_COOLDOWN", 0)
async def test_server_restart_process_error(
    hass: HomeAssistant,
    mock_create_subprocess: AsyncMock,
    server_stdout: list[str],
    rest_client: AsyncMock,
    server: Server,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test that the server is restarted on error."""
    mock_create_subprocess.return_value.wait.side_effect = [Exception, None, None, None]

    await server.start()
    mock_create_subprocess.assert_awaited_once()
    mock_create_subprocess.reset_mock()
    spawned = _watch_spawn(mock_create_subprocess)

    # Verify go2rtc binary stdout was not yet logged with warning level
    assert_server_output_not_logged(server_stdout, caplog, logging.WARNING)

    await _wait_for_respawn(spawned)
    mock_create_subprocess.assert_awaited_once()

    # Verify go2rtc binary stdout was logged with warning level
    assert_server_log_logged(
        server_stdout, caplog, "Go2rtc unexpectedly stopped, server log:"
    )

    await server.stop()


@patch("homeassistant.components.go2rtc.server._RESPAWN_COOLDOWN", 0)
async def test_server_restart_api_error(
    hass: HomeAssistant,
    mock_create_subprocess: AsyncMock,
    server_stdout: list[str],
    rest_client: AsyncMock,
    server: Server,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test that the server is restarted on error."""
    rest_client.streams.list.side_effect = Exception

    await server.start()
    mock_create_subprocess.assert_awaited_once()
    mock_create_subprocess.reset_mock()
    spawned = _watch_spawn(mock_create_subprocess)

    # Verify go2rtc binary stdout was not yet logged with warning level
    assert_server_output_not_logged(server_stdout, caplog, logging.WARNING)

    await _wait_for_respawn(spawned)
    mock_create_subprocess.assert_awaited_once()
    mock_create_subprocess.return_value.terminate.assert_called_once()

    # Verify go2rtc binary stdout was logged with warning level
    assert_server_log_logged(
        server_stdout, caplog, "Go2rtc unexpectedly stopped, server log:"
    )

    await server.stop()


@patch("homeassistant.components.go2rtc.server._RESPAWN_COOLDOWN", 0)
async def test_server_restart_error(
    hass: HomeAssistant,
    mock_create_subprocess: AsyncMock,
    server_stdout: list[str],
    rest_client: AsyncMock,
    server: Server,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test error handling when exception is raised during restart."""
    rest_client.streams.list.side_effect = Exception
    # The failed stop keeps the process, so the final stop terminates it again
    mock_create_subprocess.return_value.terminate.side_effect = [Exception, None, None]

    await server.start()
    mock_create_subprocess.assert_awaited_once()
    mock_create_subprocess.reset_mock()
    spawned = _watch_spawn(mock_create_subprocess)

    # Verify go2rtc binary stdout was not yet logged with warning level
    assert_server_output_not_logged(server_stdout, caplog, logging.WARNING)

    await _wait_for_respawn(spawned)
    mock_create_subprocess.assert_awaited_once()

    # Verify go2rtc binary stdout was logged with warning level
    assert_server_log_logged(
        server_stdout, caplog, "Go2rtc unexpectedly stopped, server log:"
    )

    assert "Unexpected error when restarting go2rtc server" in caplog.text

    await server.stop()


@pytest.mark.parametrize(
    ("server_stdout", "expected_stdout"),
    [
        (
            [
                "09:00:03.467 INF [api] listen addr=127.0.0.1:1984",
                "10:27:02.622 WRN producer.go:170 >"
                ' error="read tcp 192.168.1.96:42550->192.168.1.145:554: i/o timeout"'
                " url=rtsp://admin:hunter2@192.168.1.145:554/Preview_01_sub",
                "10:27:02.623 WRN [streams] url=http://192.168.1.145/snapshot"
                "?auth=token&channel=0&user=admin&password=hunter2",
                "10:27:02.624 WRN [streams] url=http://camera.local"
                "?user=alice@example.com",
            ],
            [
                "10:27:02.622 WRN producer.go:170 >"
                ' error="read tcp 192.168.1.96:42550->192.168.1.145:554: i/o timeout"'
                " url=rtsp://****@192.168.1.145:554/Preview_01_sub",
                "10:27:02.623 WRN [streams] url=http://192.168.1.145/snapshot"
                "?auth=****&channel=0&user=****&password=****",
                "10:27:02.624 WRN [streams] url=http://camera.local?user=****",
            ],
        )
    ],
)
@pytest.mark.usefixtures("mock_write_config_file", "rest_client")
async def test_credentials_redacted_from_server_output(
    hass: HomeAssistant,
    mock_create_subprocess: MagicMock,
    server: Server,
    caplog: pytest.LogCaptureFixture,
    expected_stdout: list[str],
) -> None:
    """Test credentials in urls are redacted from the logged server output."""
    await server.start()
    await hass.async_block_till_done()

    assert_server_output_logged(expected_stdout, caplog, logging.WARNING)
    assert "hunter2" not in caplog.text
    assert "token" not in caplog.text
    assert "alice@example.com" not in caplog.text

    await server.stop()
