"""Tests for writing the archive of a backup in a separate process."""

import asyncio
from collections.abc import Generator
from io import BytesIO
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tarfile
import threading
import time
from typing import Any
from unittest.mock import Mock, patch

import pytest
from securetar import SecureTarFile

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

    await async_write_archive(hass, tar_file_path, **arguments)

    _assert_archive(tar_file_path)


async def test_async_write_archive_error(
    hass: HomeAssistant, tmp_path: Path, arguments: dict[str, Any]
) -> None:
    """Test an incomplete archive is removed after an error."""
    tar_file_path = tmp_path / "test.tar"
    arguments["config_dir"] = str(tmp_path / "missing")

    with pytest.raises(
        BackupReaderWriterError,
        match=r"test\.tar \(exit code 1\): .*missing.* No such file or directory",
    ):
        await async_write_archive(hass, tar_file_path, **arguments)

    assert not tar_file_path.exists()


async def test_async_write_archive_cancelled(
    hass: HomeAssistant, tmp_path: Path, config_dir: Path, arguments: dict[str, Any]
) -> None:
    """Test the process is stopped and its archive removed when it is cancelled."""
    tar_file_path = tmp_path / "test.tar"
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
        async with asyncio.timeout(10):
            while not tar_file_path.exists():
                await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    assert processes[0].returncode == -9
    assert not tar_file_path.exists()


def test_write_archive_exits_with_home_assistant(
    tmp_path: Path, config_dir: Path, arguments: dict[str, Any]
) -> None:
    """Test the process removes its archive and exits when Home Assistant is gone."""
    tar_file_path = tmp_path / "test.tar"
    arguments["tar_file_path"] = str(tar_file_path)
    with (config_dir / "big_file").open("wb") as file:
        file.truncate(2**40)

    with subprocess.Popen(
        [sys.executable, "-P", write_archive.__file__], stdin=subprocess.PIPE
    ) as process:
        assert process.stdin is not None
        process.stdin.write(json.dumps(arguments).encode() + b"\n")
        process.stdin.flush()
        for _ in range(1000):
            if tar_file_path.exists():
                break
            time.sleep(0.01)
        assert tar_file_path.exists()
        assert process.poll() is None

        # The system does this as well when Home Assistant is killed
        process.stdin.close()
        assert process.wait(timeout=10) == 1

    assert not tar_file_path.exists()


def test_exit_with_home_assistant(tmp_path: Path) -> None:
    """Test waiting until Home Assistant is gone."""
    tar_file_path = tmp_path / "test.tar"
    tar_file_path.touch()
    read_fd, write_fd = os.pipe()

    with (
        open(read_fd, encoding="utf-8") as stdin,
        patch("sys.stdin", stdin),
        patch("os._exit") as mock_exit,
    ):
        thread = threading.Thread(
            target=write_archive.exit_with_home_assistant, args=(str(tar_file_path),)
        )
        thread.start()
        thread.join(0.1)
        assert thread.is_alive()
        assert tar_file_path.exists()

        os.close(write_fd)
        thread.join(10)

    mock_exit.assert_called_once_with(1)
    assert not tar_file_path.exists()


@pytest.fixture
def mock_thread() -> Generator[None]:
    """Don't wait for Home Assistant to be gone in a thread, it exits this process."""
    with patch("threading.Thread"):
        yield


@pytest.mark.usefixtures("mock_thread")
def test_run_write_archive(tmp_path: Path, arguments: dict[str, Any]) -> None:
    """Test running the file which writes the archive."""
    tar_file_path = tmp_path / "test.tar"
    arguments["tar_file_path"] = str(tar_file_path)

    with patch("sys.stdin", Mock(buffer=BytesIO(json.dumps(arguments).encode()))):
        runpy.run_path(write_archive.__file__, run_name="__main__")

    _assert_archive(tar_file_path)


@pytest.mark.usefixtures("mock_thread")
def test_run_write_archive_error(tmp_path: Path, arguments: dict[str, Any]) -> None:
    """Test an error in the file which writes the archive."""
    arguments["config_dir"] = str(tmp_path / "missing")
    arguments["tar_file_path"] = str(tmp_path / "test.tar")

    with (
        patch("sys.stdin", Mock(buffer=BytesIO(json.dumps(arguments).encode()))),
        pytest.raises(SystemExit, match="No such file or directory"),
    ):
        runpy.run_path(write_archive.__file__, run_name="__main__")
