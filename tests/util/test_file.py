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
    safe_join_path,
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


ODD_NAMES = ("...", "%2e%2e", "..\\x", "~", " .. ", "..a", "a" * 300, "a\nb", "\u202e")


@pytest.mark.parametrize("allow_symlinks_outside", [False, True])
@pytest.mark.parametrize(
    ("base", "parts", "expected"),
    [
        ("/base", ("a", "b/c"), "/base/a/b/c"),
        ("/base", ("a//b/./c/../d",), "/base/a/b/d"),
        ("/base", ("../base/x",), "/base/x"),
        ("/base", ("/base/x",), "/base/x"),
        (Path("/x/../base//"), ("a",), "/base/a"),
        ("/base", ("", "."), "/base"),
        ("/base", ODD_NAMES, "/base/" + "/".join(ODD_NAMES)),
    ],
)
def test_safe_join_path(
    base: str | Path,
    parts: tuple[str, ...],
    expected: str,
    allow_symlinks_outside: bool,
) -> None:
    """Test that safe_join_path returns the path in the base folder."""
    path = safe_join_path(base, *parts, allow_symlinks_outside=allow_symlinks_outside)
    assert path == Path(expected)


@pytest.mark.parametrize("allow_symlinks_outside", [False, True])
@pytest.mark.parametrize(
    ("base", "parts", "error"),
    [
        ("/base", ("a/../../x",), "outside the base folder"),
        ("/base", ("a", "/etc", "b"), "outside the base folder"),
        ("/base", ("../base2/x",), "outside the base folder"),
        ("", ("x",), "must be an absolute path"),
        (Path("base"), ("x",), "must be an absolute path"),
        ("/base", ("bad\0/../x",), "NUL character"),
        ("/ba\0se", ("x",), "NUL character"),
    ],
)
def test_safe_join_path_rejected(
    base: str | Path,
    parts: tuple[str, ...],
    error: str,
    allow_symlinks_outside: bool,
) -> None:
    """Test that safe_join_path raises ValueError for a path it must not return."""
    with pytest.raises(ValueError, match=error):
        safe_join_path(base, *parts, allow_symlinks_outside=allow_symlinks_outside)


@pytest.fixture
def symlink_tree(tmp_path: Path) -> Path:
    """Create a base folder with symlinks inside and outside of it."""
    root = tmp_path.resolve()
    (root / "base" / "sub").mkdir(parents=True)
    (root / "base2").mkdir()
    (root / "outside").mkdir()
    (root / "outside" / "secret").write_text("secret", encoding="utf8")
    links = {
        "base/out_dir": root / "outside",
        "base/out_file": root / "outside" / "secret",
        "base/dangling": root / "outside" / "new",
        "base/out_rel": Path("../outside"),
        "base/chain": Path("out_rel"),
        "base/sibling": root / "base2",
        "base/sub/up2": Path("../.."),
        "base/sub/back": Path(".."),
        "base/in_link": Path("sub"),
        "base/loop1": Path("loop2"),
        "base/loop2": Path("loop1"),
        "linked_base": root / "base",
    }
    for link, target in links.items():
        (root / link).symlink_to(target)
    return root


@pytest.mark.parametrize(
    ("base", "part", "resolved", "unresolved"),
    [
        # Symlinks that point outside base
        ("base", "out_dir/secret", None, "base/out_dir/secret"),
        ("base", "out_file", None, "base/out_file"),
        ("base", "dangling", None, "base/dangling"),
        ("base", "chain/secret", None, "base/chain/secret"),
        ("base", "sibling/x", None, "base/sibling/x"),
        ("base", "sub/up2/../up2", None, "base/sub/up2"),
        # Paths whose real location is in base
        ("base", "in_link/x", "base/sub/x", "base/in_link/x"),
        ("base", "out_dir/../base/sub", "base/sub", "base/base/sub"),
        ("base", "sub/back", "base", "base/sub/back"),
        ("base", "{root}/linked_base/sub", "base/sub", None),
        ("linked_base", "sub", "base/sub", "linked_base/sub"),
        ("base", "new/dir/file", "base/new/dir/file", "base/new/dir/file"),
        # A symlink loop stays in base
        ("base", "loop1/x", "base/loop1/x", "base/loop1/x"),
    ],
)
def test_safe_join_path_symlinks(
    symlink_tree: Path,
    base: str,
    part: str,
    resolved: str | None,
    unresolved: str | None,
) -> None:
    """Test symlinks are resolved, unless allow_symlinks_outside is set."""
    base_path = symlink_tree / base
    part = part.format(root=symlink_tree)

    if resolved is None:
        with pytest.raises(ValueError, match="outside the base folder"):
            safe_join_path(base_path, part)
    else:
        path = safe_join_path(base_path, part)
        assert path == symlink_tree / resolved
        assert safe_join_path(base_path, str(path)) == path

    # allow_symlinks_outside does no I/O, so it can run in the event loop
    with (
        patch("os.lstat", side_effect=AssertionError("lstat")),
        patch("os.stat", side_effect=AssertionError("stat")),
        patch("os.readlink", side_effect=AssertionError("readlink")),
    ):
        if unresolved is None:
            with pytest.raises(ValueError, match="outside the base folder"):
                safe_join_path(base_path, part, allow_symlinks_outside=True)
        else:
            path = safe_join_path(base_path, part, allow_symlinks_outside=True)
            assert path == symlink_tree / unresolved
