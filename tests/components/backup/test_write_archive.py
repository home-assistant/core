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
    "excludes": ["*.log", "big_file", "*backups"],
    "password": "hunter2",
}
# This isn't buffered, so the archive has a size as soon as it's written.
LARGE_JSON = json.dumps("x" * 2**20)


@pytest.fixture
def hass_config_dir(tmp_path: Path) -> str:
    """Create a config dir."""
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    (config_dir / "backups").mkdir()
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
    """Wait until an incomplete archive is written."""
    async with asyncio.timeout(5):
        while not any(path.stat().st_size for path in directory.glob("*.partial")):
            await asyncio.sleep(0.01)


@pytest.fixture
async def process(hass_config_dir: str) -> AsyncGenerator[asyncio.subprocess.Process]:
    """Start a process which writes an archive until it is stopped."""
    partial_path = Path(hass_config_dir) / "backups/ha_backup_running.partial"
    partial_path.touch()
    arguments = ARGUMENTS | {
        "backup_json": LARGE_JSON,
        "bufsize": 4194304,
        "config_dir": hass_config_dir,
        "create_version": 3,
        "excludes": ["*backups"],
        "tar_file_path": str(partial_path),
    }
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-P", write_archive.__file__, stdin=asyncio.subprocess.PIPE
    )
    try:
        assert process.stdin is not None
        process.stdin.write(json.dumps(arguments).encode() + b"\n")
        await _async_wait_for_partial_archive(partial_path.parent)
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
    assert not list((tmp_path / "config/tmp_backups").iterdir())


async def test_async_write_archive_without_marker(
    hass: HomeAssistant, tmp_path: Path
) -> None:
    """Test writing an archive which can't have a marker."""
    (tmp_path / "config/tmp_backups").touch()

    await async_write_archive(hass, tmp_path / "test.tar", **ARGUMENTS)

    _assert_archive(tmp_path / "test.tar")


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
    (tmp_path / "test.tar").touch()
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
    ("config_dir_name", "tar_file_name", "expected_error"),
    [
        pytest.param(
            "missing",
            "test.tar",
            pytest.raises(
                BackupReaderWriterError,
                match=r"archive \(exit code 1\): .*No such file or directory.*Error\)$",
            ),
            id="archive_incomplete",
        ),
        pytest.param(
            "config",
            "missing/test.tar",
            pytest.raises(FileNotFoundError),
            id="archive_not_created",
        ),
    ],
)
async def test_async_write_archive_error(
    hass: HomeAssistant,
    tmp_path: Path,
    config_dir_name: str,
    tar_file_name: str,
    expected_error: AbstractContextManager[Any],
) -> None:
    """Test an incomplete archive is removed after an error."""
    hass.config.config_dir = str(tmp_path / config_dir_name)

    with expected_error:
        await async_write_archive(hass, tmp_path / tar_file_name, **ARGUMENTS)

    assert not list(tmp_path.glob("test.tar"))
    assert not list(tmp_path.glob("**/*.partial*"))


async def test_async_write_archive_rename_error(
    hass: HomeAssistant, tmp_path: Path
) -> None:
    """Test the archive is removed when it can't get the name of its backup."""
    (tmp_path / "test.tar").mkdir()
    # The archive can't have a marker either.
    (tmp_path / "config/tmp_backups").touch()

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
    tmp_backups = tmp_path / "config/tmp_backups"
    tmp_backups.mkdir()
    (tmp_backups / "ha_backup_1.partial").touch()
    processes: list[asyncio.subprocess.Process] = []
    create_subprocess_exec = asyncio.create_subprocess_exec

    async def capture_process(*args: Any, **kwargs: Any) -> asyncio.subprocess.Process:
        processes.append(await create_subprocess_exec(*args, **kwargs))
        return processes[0]

    with patch("asyncio.create_subprocess_exec", side_effect=capture_process):
        task = hass.async_create_task(
            async_write_archive(
                hass,
                tmp_path / "test.tar",
                **ARGUMENTS | {"backup_json": LARGE_JSON, "excludes": []},
            )
        )
        await _async_wait_for_partial_archive(tmp_path)
        # An earlier one is gone, and this one can be found if everything is killed.
        names = [f"{path.name}.marker" for path in tmp_path.glob("*.partial")]
        assert [path.name for path in tmp_backups.iterdir()] == names
        stop(task, processes[0])
        with expected_error:
            await task

    assert processes[0].returncode == -signal.SIGKILL
    assert {path.name for path in tmp_path.iterdir()} == {"config"}
    assert not list(tmp_backups.iterdir())


@pytest.mark.parametrize(
    "target",
    [
        "homeassistant.components.backup.util.remove_partial_archives",
        "pathlib.Path.replace",
    ],
)
async def test_async_write_archive_cancelled_during_job(
    hass: HomeAssistant, tmp_path: Path, target: str
) -> None:
    """Test a job in the executor doesn't go on after its backup is cancelled."""
    started = asyncio.Event()
    finish = threading.Event()

    def job(_: Path) -> None:
        hass.loop.call_soon_threadsafe(started.set)
        finish.wait(5)

    with patch(target, side_effect=job):
        task = hass.async_create_task(
            async_write_archive(hass, tmp_path / "test.tar", **ARGUMENTS)
        )
        await started.wait()
        task.cancel()
        assert not (await asyncio.wait([task], timeout=0.1))[0]
        finish.set()
        with pytest.raises(asyncio.CancelledError):
            await task

    assert {path.name for path in tmp_path.iterdir()} == {"config"}
    assert not list((tmp_path / "config/tmp_backups").iterdir())


async def test_async_write_archive_left_behind(
    hass: HomeAssistant, process: asyncio.subprocess.Process
) -> None:
    """Test only incomplete archives of this installation are removed."""
    config_dir = Path(hass.config.path())
    backups = config_dir / "backups"
    (config_dir / "tmp_backups").mkdir()
    for name in (
        "backups/ha_backup_1.partial",
        "tmp_backups/ha_backup_1.partial.marker",
        # A backup which is only stored elsewhere doesn't need a marker.
        "tmp_backups/ha_backup_2.partial",
    ):
        (config_dir / name).touch()
    # This can't be removed.
    (config_dir / "tmp_backups/ha_backup_3.partial").mkdir()

    def files() -> set[str]:
        return {str(path.relative_to(config_dir)) for path in config_dir.glob("*/*")}

    # The archive isn't found while another directory is in the place of backups.
    backups.rename(config_dir / "not_mounted")
    backups.mkdir()
    await async_write_archive(hass, backups / "test.tar", **ARGUMENTS)
    assert files() == {
        "backups/test.tar",
        "not_mounted/ha_backup_1.partial",
        "not_mounted/ha_backup_running.partial",
        "tmp_backups/ha_backup_1.partial.marker",
        "tmp_backups/ha_backup_3.partial",
    }

    (backups / "test.tar").unlink()
    backups.rmdir()
    (config_dir / "not_mounted").rename(backups)
    await async_write_archive(hass, backups / "test.tar", **ARGUMENTS)
    # Another installation still writes to ha_backup_running.partial.
    assert process.returncode is None
    assert files() == {
        "backups/ha_backup_running.partial",
        "backups/test.tar",
        "tmp_backups/ha_backup_3.partial",
    }
    _assert_archive(backups / "test.tar")


async def test_async_write_archive_backups_missing(
    hass: HomeAssistant, tmp_path: Path
) -> None:
    """Test the marker stays if the archive isn't found after it's written."""
    backups = tmp_path / "config/backups"
    not_mounted = tmp_path / "not_mounted"

    with (
        patch(
            "homeassistant.components.backup.util._async_run_write_archive",
            side_effect=lambda _: backups.rename(not_mounted),
        ),
        pytest.raises(FileNotFoundError),
    ):
        await async_write_archive(hass, backups / "test.tar", **ARGUMENTS)

    [archive] = not_mounted.iterdir()
    [marker] = (tmp_path / "config/tmp_backups").iterdir()
    assert marker.name == f"{archive.name}.marker"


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


async def test_write_archive_removed(hass_config_dir: str) -> None:
    """Test an archive which was removed by a later backup isn't created again."""
    arguments = ARGUMENTS | {
        "bufsize": 4194304,
        "config_dir": hass_config_dir,
        "create_version": 3,
        "tar_file_path": f"{hass_config_dir}/backups/ha_backup_1.partial",
    }
    with pytest.raises(FileNotFoundError):
        write_archive.write_archive(**arguments)
    assert not list(Path(hass_config_dir, "backups").iterdir())
