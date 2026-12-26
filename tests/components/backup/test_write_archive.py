"""Tests for writing the archive of a backup in a separate process."""

import asyncio
from collections.abc import AsyncGenerator, Generator
from contextlib import suppress
from io import BytesIO
import json
import os
from pathlib import Path
import runpy
import sys
import tarfile
import time
from typing import Any
from unittest.mock import Mock, patch

import pytest
from securetar import SecureTarArchive, SecureTarError, SecureTarFile

from homeassistant.components.backup import write_archive
from homeassistant.components.backup.models import BackupReaderWriterError
from homeassistant.components.backup.util import async_write_archive
from homeassistant.core import HomeAssistant


@pytest.fixture
def config_dir(tmp_path: Path) -> Path:
    """Create a config dir."""
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    (config_dir / "configuration.yaml").write_text("test")
    (config_dir / "home-assistant.log").write_text("test")
    return config_dir


@pytest.fixture
def arguments(config_dir: Path) -> dict[str, Any]:
    """Return the arguments to write an archive."""
    return {
        "backup_json": '{"name": "Zoë"}',
        "bufsize": 4194304,
        "config_dir": str(config_dir),
        "create_version": 3,
        "excludes": ["*.log"],
        "password": "hunter2",
    }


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
        with SecureTarFile(
            fileobj=core_tar_io, gzip=True, password="hunter2"
        ) as core_tar:
            assert core_tar.getnames() == ["data", "data/configuration.yaml"]


async def test_async_write_archive(
    hass: HomeAssistant, tmp_path: Path, arguments: dict[str, Any]
) -> None:
    """Test writing an archive."""
    tar_file_path = tmp_path / "test.tar"

    with patch(
        "asyncio.create_subprocess_exec", wraps=asyncio.create_subprocess_exec
    ) as mock_create_subprocess_exec:
        await async_write_archive(hass, tar_file_path, **arguments)

    # Without this option, http.py of this integration hides the standard module
    assert mock_create_subprocess_exec.call_args.args[1] == "-P"
    _assert_archive(tar_file_path)
    assert not (tmp_path / "backup.partial").exists()


@pytest.mark.parametrize(
    ("config_dir_name", "tar_file_name"),
    [
        pytest.param("missing", "test.tar", id="archive_incomplete"),
        pytest.param("config", "missing/test.tar", id="archive_not_created"),
    ],
)
async def test_async_write_archive_error(
    hass: HomeAssistant,
    tmp_path: Path,
    arguments: dict[str, Any],
    config_dir_name: str,
    tar_file_name: str,
) -> None:
    """Test an incomplete archive is removed after an error."""
    tar_file_path = tmp_path / tar_file_name
    arguments["config_dir"] = str(tmp_path / config_dir_name)

    with pytest.raises(
        BackupReaderWriterError,
        match=r"archive \(exit code 1\): .*No such file or directory.*Error\)$",
    ):
        await async_write_archive(hass, tar_file_path, **arguments)

    assert not tar_file_path.exists()
    assert not (tmp_path / "backup.partial").exists()


async def test_async_write_archive_rename_error(
    hass: HomeAssistant, tmp_path: Path, arguments: dict[str, Any]
) -> None:
    """Test the archive is removed when it can't get the name of the backup."""
    tar_file_path = tmp_path / "test.tar"
    tar_file_path.mkdir()

    with pytest.raises(IsADirectoryError):
        await async_write_archive(hass, tar_file_path, **arguments)

    assert not (tmp_path / "backup.partial").exists()


async def test_async_write_archive_left_behind(
    hass: HomeAssistant, tmp_path: Path, arguments: dict[str, Any]
) -> None:
    """Test an archive is complete when a process still writes to an earlier one."""
    tar_file_path = tmp_path / "test.tar"

    with (tmp_path / "backup.partial").open("w") as file:
        await async_write_archive(hass, tar_file_path, **arguments)
        file.write("test")

    _assert_archive(tar_file_path)


async def test_async_write_archive_cancelled(
    hass: HomeAssistant, tmp_path: Path, config_dir: Path, arguments: dict[str, Any]
) -> None:
    """Test the process is stopped and its archive removed when it is cancelled."""
    tar_file_path = tmp_path / "test.tar"
    partial_path = tmp_path / "backup.partial"
    with (config_dir / "big_file").open("wb") as file:
        file.truncate(2**40)
    processes: list[asyncio.subprocess.Process] = []
    create_subprocess_exec = asyncio.create_subprocess_exec

    async def capture_process(*args: Any, **kwargs: Any) -> asyncio.subprocess.Process:
        processes.append(await create_subprocess_exec(*args, **kwargs))
        return processes[0]

    with patch("asyncio.create_subprocess_exec", side_effect=capture_process):
        task = hass.async_create_task(
            async_write_archive(hass, tar_file_path, **arguments)
        )
        try:
            async with asyncio.timeout(5):
                while not partial_path.exists():
                    await asyncio.sleep(0.01)
            # An incomplete archive must not have the name of a backup
            assert not tar_file_path.exists()
        finally:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

    assert processes[0].returncode == -9
    assert not partial_path.exists()
    assert not tar_file_path.exists()


@pytest.fixture
async def process(
    tmp_path: Path, config_dir: Path, arguments: dict[str, Any]
) -> AsyncGenerator[asyncio.subprocess.Process]:
    """Start the process which writes the archive, it doesn't finish on its own."""
    arguments["tar_file_path"] = str(tmp_path / "test.tar")
    with (config_dir / "big_file").open("wb") as file:
        file.truncate(2**40)

    process = await asyncio.create_subprocess_exec(
        sys.executable, "-P", write_archive.__file__, stdin=asyncio.subprocess.PIPE
    )
    try:
        assert process.stdin is not None
        process.stdin.write(json.dumps(arguments).encode() + b"\n")
        await process.stdin.drain()
        yield process
    finally:
        with suppress(ProcessLookupError):
            process.kill()
        await process.wait()


async def test_write_archive_home_assistant_gone(
    tmp_path: Path, process: asyncio.subprocess.Process
) -> None:
    """Test the process removes its archive and exits when Home Assistant is gone."""
    tar_file_path = tmp_path / "test.tar"
    assert process.stdin is not None

    async with asyncio.timeout(5):
        while not tar_file_path.exists():
            await asyncio.sleep(0.01)
        assert process.returncode is None
        # The system does this as well when Home Assistant is killed
        process.stdin.close()
        assert await process.wait() == 1

    assert not tar_file_path.exists()


async def test_write_archive_home_assistant_gone_early(
    tmp_path: Path, process: asyncio.subprocess.Process
) -> None:
    """Test no archive is left when Home Assistant is gone before it is created."""
    assert process.stdin is not None

    async with asyncio.timeout(5):
        process.stdin.close()
        assert await process.wait() == 1

    assert not (tmp_path / "test.tar").exists()


@pytest.mark.parametrize("tar_file_name", ["test.tar", "already_removed.tar"])
def test_exit_with_home_assistant(tmp_path: Path, tar_file_name: str) -> None:
    """Test removing the archive when Home Assistant is gone."""
    (tmp_path / "test.tar").touch()
    tar_file_path = tmp_path / tar_file_name
    read_fd, write_fd = os.pipe()
    os.close(write_fd)

    with (
        open(read_fd, encoding="utf-8") as stdin,
        patch("sys.stdin", stdin),
        patch("os._exit") as mock_exit,
    ):
        write_archive.exit_with_home_assistant(str(tar_file_path))

    mock_exit.assert_called_once_with(1)
    assert not tar_file_path.exists()


@pytest.fixture
def mock_thread(tmp_path: Path) -> Generator[None]:
    """Don't wait for Home Assistant to be gone in a thread, it exits this process."""

    def assert_archive_exists(**kwargs: Any) -> Mock:
        assert (tmp_path / "test.tar").exists()
        return Mock()

    with patch("threading.Thread", side_effect=assert_archive_exists) as mock_thread:
        yield
    mock_thread.assert_called_once()


@pytest.mark.usefixtures("mock_thread")
def test_run_write_archive(tmp_path: Path, arguments: dict[str, Any]) -> None:
    """Test running the file which writes the archive."""
    tar_file_path = tmp_path / "test.tar"
    arguments["tar_file_path"] = str(tar_file_path)

    with (
        patch("sys.stdin", Mock(buffer=BytesIO(json.dumps(arguments).encode()))),
        patch("securetar.SecureTarArchive", wraps=SecureTarArchive) as mock_archive,
    ):
        runpy.run_path(write_archive.__file__, run_name="__main__")

    mock_archive.assert_called_once_with(
        tar_file_path, "w", bufsize=4194304, create_version=3, password="hunter2"
    )
    _assert_archive(tar_file_path)


@pytest.mark.parametrize(
    "error", [OSError("Boom!"), SecureTarError("Boom!"), tarfile.TarError("Boom!")]
)
@pytest.mark.usefixtures("mock_thread")
def test_run_write_archive_error(
    tmp_path: Path, arguments: dict[str, Any], error: Exception
) -> None:
    """Test an error in the file which writes the archive."""
    arguments["tar_file_path"] = str(tmp_path / "test.tar")

    with (
        patch("sys.stdin", Mock(buffer=BytesIO(json.dumps(arguments).encode()))),
        patch("securetar.atomic_contents_add", side_effect=error),
        pytest.raises(SystemExit, match=rf"^Boom! \({type(error).__name__}\)$"),
    ):
        runpy.run_path(write_archive.__file__, run_name="__main__")
