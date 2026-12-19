"""Test Home Assistant file utility functions."""

from collections.abc import Callable
import os
from pathlib import Path
import re
from unittest.mock import patch

import py
import pytest

from homeassistant.util.file import (
    WriteError,
    move_file_if_unchanged,
    write_utf8_file,
    write_utf8_file_atomic,
)


@pytest.mark.parametrize("func", [write_utf8_file, write_utf8_file_atomic])
def test_write_utf8_file_atomic_private(tmpdir: py.path.local, func) -> None:
    """Test files can be written as 0o600 or 0o644."""
    test_dir = tmpdir.mkdir("files")
    test_file = Path(test_dir / "test.json")

    func(test_file, '{"some":"data"}', False)
    with open(test_file, encoding="utf8") as fh:
        assert fh.read() == '{"some":"data"}'
    assert os.stat(test_file).st_mode & 0o777 == 0o644

    func(test_file, '{"some":"data"}', True)
    with open(test_file, encoding="utf8") as fh:
        assert fh.read() == '{"some":"data"}'
    assert os.stat(test_file).st_mode & 0o777 == 0o600

    func(test_file, b'{"some":"data"}', True, mode="wb")
    with open(test_file, encoding="utf8") as fh:
        assert fh.read() == '{"some":"data"}'
    assert os.stat(test_file).st_mode & 0o777 == 0o600


def test_write_utf8_file_fails_at_creation(tmpdir: py.path.local) -> None:
    """Test that failed creation of the temp file does not create an empty file."""
    test_dir = tmpdir.mkdir("files")
    test_file = Path(test_dir / "test.json")

    with (
        pytest.raises(WriteError),
        patch(
            "homeassistant.util.file.tempfile.NamedTemporaryFile", side_effect=OSError
        ),
    ):
        write_utf8_file(test_file, '{"some":"data"}', False)

    assert not os.path.exists(test_file)


def test_write_utf8_file_fails_at_rename(
    tmpdir: py.path.local, caplog: pytest.LogCaptureFixture
) -> None:
    """Test that if rename fails not not remove, we do not log the failed cleanup."""
    test_dir = tmpdir.mkdir("files")
    test_file = Path(test_dir / "test.json")

    with (
        pytest.raises(WriteError),
        patch("homeassistant.util.file.os.replace", side_effect=OSError),
    ):
        write_utf8_file(test_file, '{"some":"data"}', False)

    assert not os.path.exists(test_file)

    assert "File replacement cleanup failed" not in caplog.text


def test_write_utf8_file_fails_at_rename_and_remove(
    tmpdir: py.path.local, caplog: pytest.LogCaptureFixture
) -> None:
    """Test that if rename and remove both fail, we log the failed cleanup."""
    test_dir = tmpdir.mkdir("files")
    test_file = Path(test_dir / "test.json")

    with (
        pytest.raises(WriteError),
        patch("homeassistant.util.file.os.remove", side_effect=OSError),
        patch("homeassistant.util.file.os.replace", side_effect=OSError),
    ):
        write_utf8_file(test_file, '{"some":"data"}', False)

    assert "File replacement cleanup failed" in caplog.text


@pytest.mark.parametrize("func", [write_utf8_file, write_utf8_file_atomic])
def test_write_utf8_file_with_non_ascii_content(tmp_path: Path, func) -> None:
    """Test files with non-ASCII content can be written even when locale is ASCII."""
    test_file = tmp_path / "test.json"
    non_ascii_data = '{"name":"自动化","emoji":"🏠"}'

    with patch("locale.getpreferredencoding", return_value="ascii"):
        func(test_file, non_ascii_data, False)

    file_text = test_file.read_text(encoding="utf-8")
    assert file_text == non_ascii_data


@pytest.mark.parametrize(
    ("func", "target"),
    [
        (write_utf8_file, "homeassistant.util.file.os.replace"),
        (write_utf8_file_atomic, "homeassistant.util.file.AtomicWriter.open"),
    ],
)
def test_write_utf8_file_raises_without_logging(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    func: Callable[..., None],
    target: str,
) -> None:
    """Test a failed write raises an error naming the file and logs nothing."""
    test_file = tmp_path / "test.json"

    with (
        pytest.raises(
            WriteError, match=re.escape(f"Saving file {test_file} failed: Disk full")
        ),
        patch(target, side_effect=OSError("Disk full")),
    ):
        func(str(test_file), '{"some":"data"}', False)

    assert caplog.text == ""


def test_write_utf8_file_atomic_fails(tmpdir: py.path.local) -> None:
    """Test OSError from write_utf8_file_atomic is rethrown as WriteError."""
    test_dir = tmpdir.mkdir("files")
    test_file = Path(test_dir / "test.json")

    with (
        pytest.raises(WriteError),
        patch("homeassistant.util.file.AtomicWriter.open", side_effect=OSError),
    ):
        write_utf8_file_atomic(test_file, '{"some":"data"}', False)

    assert not os.path.exists(test_file)


@pytest.mark.parametrize(
    ("mode", "payload", "expected"),
    [("w", "温度", "温度".encode()), ("wb", b"thermal", b"thermal")],
)
def test_atomic_write_without_overwrite(
    tmp_path: Path, mode: str, payload: str | bytes, expected: bytes
) -> None:
    """Create a file once and preserve it on a destination collision."""
    path = tmp_path / "store"
    write_utf8_file_atomic(str(path), payload, mode=mode, overwrite=False)
    assert path.read_bytes() == expected
    snapshot = path.stat()
    assert snapshot.st_mode & 0o777 == 0o644

    with pytest.raises(FileExistsError):
        write_utf8_file_atomic(str(path), b"replacement", mode="wb", overwrite=False)

    assert path.read_bytes() == expected
    assert path.stat().st_ino == snapshot.st_ino
    assert list(tmp_path.iterdir()) == [path]


def test_atomic_write_without_overwrite_wraps_other_errors(tmp_path: Path) -> None:
    """Keep write failures distinct from collisions."""
    path = tmp_path / "missing_directory" / "store"
    with pytest.raises(WriteError) as err:
        write_utf8_file_atomic(str(path), "data", overwrite=False)
    assert isinstance(err.value.__cause__, FileNotFoundError)
    assert not path.exists()


def test_move_file_if_unchanged(tmp_path: Path) -> None:
    """Preserve the same file and its raw contents when moving a snapshot."""
    path = tmp_path / "store"
    backup = tmp_path / "backup"
    raw = b"invalid JSON \xff"
    path.write_bytes(raw)
    snapshot = path.lstat()

    assert move_file_if_unchanged(str(path), str(backup), snapshot)
    assert not path.exists()
    assert backup.read_bytes() == raw
    assert backup.stat().st_ino == snapshot.st_ino


def test_move_file_if_unchanged_stale_snapshot(tmp_path: Path) -> None:
    """Keep a file changed in place after the caller inspected it."""
    path = tmp_path / "store"
    backup = tmp_path / "backup"
    path.write_bytes(b"old")
    snapshot = path.lstat()
    path.write_bytes(b"new")
    os.utime(path, ns=(snapshot.st_atime_ns, snapshot.st_mtime_ns + 1_000_000_000))

    assert not move_file_if_unchanged(str(path), str(backup), snapshot)
    assert path.read_bytes() == b"new"
    assert not backup.exists()


def test_move_file_if_unchanged_rejects_symlink(tmp_path: Path) -> None:
    """Leave a non-regular file and its target in place."""
    target = tmp_path / "data"
    target.write_bytes(b"data")
    path = tmp_path / "store"
    path.symlink_to(target)
    backup = tmp_path / "backup"

    assert not move_file_if_unchanged(str(path), str(backup), path.lstat())
    assert path.is_symlink()
    assert target.read_bytes() == b"data"
    assert not backup.exists()
