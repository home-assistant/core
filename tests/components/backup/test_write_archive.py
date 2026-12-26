"""Test writing the archive of a backup in a separate process."""

import asyncio
from collections.abc import AsyncGenerator, Callable
from contextlib import AbstractContextManager
import json
from pathlib import Path, PurePath
import runpy
import signal
import sys
import tarfile
import threading
import time
from typing import Any
from unittest.mock import patch

import pytest
from securetar import SecureTarFile

from homeassistant.components.backup import write_archive
from homeassistant.components.backup.models import BackupReaderWriterError
from homeassistant.components.backup.util import async_write_archive
from homeassistant.core import HomeAssistant

ARGUMENTS: dict[str, Any] = {
    "backup_json": '{"name": "Zoë"}',
    "excludes": ["*.log", "big_file"],
    "password": "hunter2",
}


@pytest.fixture
def hass_config_dir(tmp_path: Path) -> str:
    """Create a config dir."""
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    (config_dir / "configuration.yaml").write_text("test")
    (config_dir / "home-assistant.log").write_text("test")
    # An archive with this file is never complete.
    with (config_dir / "big_file").open("wb") as file:
        file.truncate(2**40)
    return str(config_dir)


def _assert_archive(path: Path) -> None:
    """Assert the contents of an archive."""
    with tarfile.open(path) as outer_tar:
        mtime = outer_tar.getmember("./backup.json").mtime
        assert mtime == pytest.approx(time.time(), abs=60)
        backup_json = outer_tar.extractfile("./backup.json")
        assert backup_json is not None
        assert json.load(backup_json) == {"name": "Zoë"}
        core_tar_io = outer_tar.extractfile("homeassistant.tar.gz")
        assert core_tar_io is not None
        assert core_tar_io.read(10) == b"SecureTar\x03"
        core_tar_io.seek(0)
        with SecureTarFile(
            fileobj=core_tar_io, gzip=True, password="hunter2"
        ) as core_tar:
            assert core_tar.getnames() == ["data", "data/configuration.yaml"]


async def _async_wait_for_partial_archive(directory: Path) -> None:
    """Wait until an incomplete archive is created."""
    async with asyncio.timeout(5):
        while not list(directory.glob("*.partial")):
            await asyncio.sleep(0.01)


@pytest.fixture
async def process(
    tmp_path: Path, hass_config_dir: str
) -> AsyncGenerator[asyncio.subprocess.Process]:
    """Start a process which writes an archive until it is stopped."""
    arguments = ARGUMENTS | {
        "bufsize": 4194304,
        "config_dir": hass_config_dir,
        "create_version": 3,
        "excludes": [],
        "tar_file_path": str(tmp_path / "ha_backup_our_uuid_1.partial"),
    }
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-P", write_archive.__file__, stdin=asyncio.subprocess.PIPE
    )
    try:
        assert process.stdin is not None
        process.stdin.write(json.dumps(arguments).encode() + b"\n")
        await _async_wait_for_partial_archive(tmp_path)
        yield process
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()


async def test_async_write_archive(hass: HomeAssistant, tmp_path: Path) -> None:
    """Test writing an archive."""
    await async_write_archive(hass, tmp_path / "test.tar", **ARGUMENTS)

    _assert_archive(tmp_path / "test.tar")
    assert not list(tmp_path.glob("*.partial"))


def test_write_archive_in_this_process(tmp_path: Path) -> None:
    """Test running the file which writes the archive in this process.

    Coverage isn't measured in the process which is started by Home Assistant.
    """
    arguments = ARGUMENTS | {
        "bufsize": 4194304,
        "config_dir": str(tmp_path),
        "create_version": 3,
        "tar_file_path": str(tmp_path / "test.tar"),
    }
    stdin_path = tmp_path / "stdin"
    stdin_path.write_text(json.dumps(arguments) + "\n")
    exited = threading.Event()

    with (
        stdin_path.open() as stdin,
        patch("sys.stdin", stdin),
        patch("signal.signal"),
        patch("os._exit", side_effect=lambda _: exited.set()),
        patch("securetar.SecureTarArchive") as mock_archive,
        patch(
            "securetar.atomic_contents_add", side_effect=tarfile.TarError
        ) as mock_add,
    ):
        with pytest.raises(SystemExit, match=r"\(TarError\)$"):
            runpy.run_path(write_archive.__file__, run_name="__main__")
        # The end of the file is the same as when Home Assistant is gone.
        assert exited.wait(5)
    assert mock_archive.call_args.kwargs["bufsize"] == 4194304
    assert mock_add.call_args.kwargs["file_filter"](PurePath("data/test.log"))


@pytest.mark.parametrize(
    ("config_dir_name", "tar_file_name"),
    [
        pytest.param("missing", "test.tar", id="archive_incomplete"),
        pytest.param("config", "missing/test.tar", id="archive_not_created"),
    ],
)
async def test_async_write_archive_error(
    hass: HomeAssistant, tmp_path: Path, config_dir_name: str, tar_file_name: str
) -> None:
    """Test an incomplete archive is removed after an error."""
    hass.config.config_dir = str(tmp_path / config_dir_name)

    with pytest.raises(
        BackupReaderWriterError,
        match=r"archive \(exit code 1\): .*No such file or directory.*Error\)$",
    ):
        await async_write_archive(hass, tmp_path / tar_file_name, **ARGUMENTS)

    assert not list(tmp_path.glob("test.tar"))
    assert not list(tmp_path.glob("*.partial"))


async def test_async_write_archive_rename_error(
    hass: HomeAssistant, tmp_path: Path
) -> None:
    """Test the archive is removed when it can't get the name of its backup."""
    (tmp_path / "test.tar").mkdir()

    with pytest.raises(IsADirectoryError):
        await async_write_archive(hass, tmp_path / "test.tar", **ARGUMENTS)

    assert not list(tmp_path.glob("*.partial"))


@pytest.mark.parametrize(
    ("stop", "expected_error"),
    [
        pytest.param(
            lambda task, process: task.cancel(),
            pytest.raises(asyncio.CancelledError),
            id="cancelled",
        ),
        pytest.param(
            lambda task, process: process.kill(),
            pytest.raises(BackupReaderWriterError, match=r"archive \(exit code -9\)"),
            id="process_killed",
        ),
    ],
)
async def test_async_write_archive_stopped(
    hass: HomeAssistant,
    tmp_path: Path,
    stop: Callable[[asyncio.Task[None], asyncio.subprocess.Process], object],
    expected_error: AbstractContextManager[Any],
) -> None:
    """Test an incomplete archive is removed when it's cancelled or its process killed."""
    processes: list[asyncio.subprocess.Process] = []
    create_subprocess_exec = asyncio.create_subprocess_exec

    async def capture_process(*args: Any, **kwargs: Any) -> asyncio.subprocess.Process:
        processes.append(await create_subprocess_exec(*args, **kwargs))
        return processes[0]

    with patch("asyncio.create_subprocess_exec", side_effect=capture_process):
        task = hass.async_create_task(
            async_write_archive(
                hass, tmp_path / "test.tar", **ARGUMENTS | {"excludes": []}
            )
        )
        await _async_wait_for_partial_archive(tmp_path)
        stop(task, processes[0])
        with expected_error:
            await task

    assert processes[0].returncode == -signal.SIGKILL
    assert {path.name for path in tmp_path.iterdir()} == {"config"}


async def test_async_write_archive_left_behind(
    hass: HomeAssistant, tmp_path: Path, process: asyncio.subprocess.Process
) -> None:
    """Test an archive is complete when a process still writes to an earlier one."""
    assert (tmp_path / "ha_backup_our_uuid_1.partial").exists()
    (tmp_path / "ha_backup_our_uuid_2.partial").mkdir()
    # Another installation can write to the same directory.
    (tmp_path / "ha_backup_other_uuid_1.partial").touch()

    await async_write_archive(hass, tmp_path / "test.tar", **ARGUMENTS)

    assert process.returncode is None
    _assert_archive(tmp_path / "test.tar")
    assert {path.name for path in tmp_path.glob("*.partial")} == {
        "ha_backup_other_uuid_1.partial",
        "ha_backup_our_uuid_2.partial",
    }


async def test_write_archive_home_assistant_gone(
    process: asyncio.subprocess.Process,
) -> None:
    """Test the process only exits when Home Assistant is gone."""
    assert process.stdin is not None
    process.send_signal(signal.SIGHUP)
    process.send_signal(signal.SIGINT)
    process.send_signal(signal.SIGTERM)
    with pytest.raises(TimeoutError):
        async with asyncio.timeout(0.5):
            await process.wait()

    # The system does this as well when Home Assistant is killed.
    process.stdin.close()
    async with asyncio.timeout(5):
        assert await process.wait() == 1
