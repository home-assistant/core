"""Test methods in backup_restore."""

from io import BytesIO
import json
from pathlib import Path
import tarfile
import tempfile
from typing import Any
from unittest import mock

import pytest
from pytest_homeassistant.common import get_fixture_path

from homeassistant import backup_restore


def restore_result_file_content(config_dir: Path) -> dict[str, Any] | None:
    """Return the content of the restore result file."""
    try:
        return json.loads((config_dir / ".HA_RESTORE_RESULT").read_text("utf-8"))
    except FileNotFoundError:
        return None


@pytest.mark.parametrize(
    ("restore_config", "expected", "restore_result"),
    [
        (
            "restore1.json",  # Empty file, so JSONDecodeError is expected
            None,
            {
                "success": False,
                "error": "Expecting value: line 1 column 1 (char 0)",
                "error_type": "JSONDecodeError",
            },
        ),
        (
            "restore2.json",  # File missing the 'password' key, so KeyError is expected
            None,
            {"success": False, "error": "'password'", "error_type": "KeyError"},
        ),
        (
            "restore3.json",  # Valid file
            backup_restore.RestoreBackupFileContent(
                backup_file_path=Path("test"),
                password="psw",
                remove_after_restore=False,
                restore_database=False,
                restore_homeassistant=True,
            ),
            None,
        ),
        (
            "restore4.json",  # Valid file
            backup_restore.RestoreBackupFileContent(
                backup_file_path=Path("test"),
                password=None,
                remove_after_restore=True,
                restore_database=True,
                restore_homeassistant=False,
            ),
            None,
        ),
    ],
)
def test_reading_the_instruction_contents(
    restore_config: str,
    expected: backup_restore.RestoreBackupFileContent | None,
    restore_result: dict[str, Any] | None,
    tmp_path: Path,
) -> None:
    """Test reading the content of the .HA_RESTORE file."""
    get_fixture_path(f"core/backup_restore/{restore_config}", None).copy(
        tmp_path / ".HA_RESTORE"
    )
    restore_file_path = tmp_path / ".HA_RESTORE"
    assert restore_file_path.exists()

    read_content = backup_restore.restore_backup_file_content(tmp_path)
    assert read_content == expected
    assert not restore_file_path.exists()
    assert restore_result_file_content(tmp_path) == restore_result


def test_reading_the_instruction_contents_missing(tmp_path: Path) -> None:
    """Test reading the content of the .HA_RESTORE file when it is missing."""
    assert not (tmp_path / ".HA_RESTORE").exists()

    read_content = backup_restore.restore_backup_file_content(tmp_path)
    assert read_content is None
    assert not (tmp_path / ".HA_RESTORE").exists()
    assert restore_result_file_content(tmp_path) is None


@pytest.mark.parametrize(
    ("restore_config"),
    [
        "restore3.json",
        "restore4.json",
    ],
)
def test_restoring_backup_that_does_not_exist(
    restore_config: str, tmp_path: Path
) -> None:
    """Test restoring a backup that does not exist."""
    get_fixture_path(f"core/backup_restore/{restore_config}", None).copy(
        tmp_path / ".HA_RESTORE"
    )
    restore_file_path = tmp_path / ".HA_RESTORE"
    assert restore_file_path.exists()
    with (
        pytest.raises(ValueError, match="Backup file test does not exist"),
    ):
        assert backup_restore.restore_backup(tmp_path.as_posix()) is False
    assert restore_result_file_content(tmp_path) == {
        "error": "Backup file test does not exist",
        "error_type": "ValueError",
        "success": False,
    }


@pytest.mark.parametrize(
    ("restore_config", "restore_result"),
    [
        (
            "restore1.json",  # Empty file, so JSONDecodeError is expected
            {
                "success": False,
                "error": "Expecting value: line 1 column 1 (char 0)",
                "error_type": "JSONDecodeError",
            },
        ),
        (
            "restore2.json",  # File missing the 'password' key, so KeyError is expected
            {"success": False, "error": "'password'", "error_type": "KeyError"},
        ),
    ],
)
def test_restoring_backup_when_instructions_can_not_be_read(
    restore_config: str, restore_result: dict[str, Any], tmp_path: Path
) -> None:
    """Test restoring a backup when instructions can not be read."""
    get_fixture_path(f"core/backup_restore/{restore_config}", None).copy(
        tmp_path / ".HA_RESTORE"
    )
    restore_file_path = tmp_path / ".HA_RESTORE"
    assert restore_file_path.exists()
    assert backup_restore.restore_backup(tmp_path.as_posix()) is False
    assert not restore_file_path.exists()
    assert restore_result_file_content(tmp_path) == restore_result


def test_restoring_backup_when_instructions_missing(tmp_path: Path) -> None:
    """Test restoring a backup when instructions are missing."""
    restore_file_path = tmp_path / ".HA_RESTORE"
    assert not restore_file_path.exists()
    assert backup_restore.restore_backup(tmp_path.as_posix()) is False
    assert not restore_file_path.exists()
    assert restore_result_file_content(tmp_path) is None


@pytest.mark.parametrize(
    ("restore_config"),
    [
        "restore3.json",
        "restore4.json",
    ],
)
def test_restoring_backup_that_is_not_a_file(
    restore_config: str, tmp_path: Path
) -> None:
    """Test restoring a backup that is not a file."""
    backup_file_path = tmp_path / "test"
    restore_file_path = tmp_path / ".HA_RESTORE"

    # Set up restore file to point to a file within the temporary directory
    restore_config = json.loads(
        get_fixture_path(f"core/backup_restore/{restore_config}", None).read_text(
            encoding="utf-8"
        )
    )
    restore_config["path"] = backup_file_path.as_posix()
    restore_file_path.write_text(json.dumps(restore_config), encoding="utf-8")
    assert restore_file_path.exists()

    # Create a directory at the backup file path to simulate
    # the backup file not being a file
    backup_file_path.mkdir(exist_ok=True)

    with (
        pytest.raises(IsADirectoryError, match="\\[Errno 21\\] Is a directory"),
    ):
        assert backup_restore.restore_backup(tmp_path.as_posix()) is False
    restore_result = restore_result_file_content(tmp_path)
    assert restore_result == {
        "error": mock.ANY,
        "error_type": "IsADirectoryError",
        "success": False,
    }
    assert restore_result["error"].startswith("[Errno 21] Is a directory:")


@pytest.mark.parametrize(
    ("restore_config"),
    [
        "restore3.json",
        "restore4.json",
    ],
)
def test_aborting_for_older_versions(restore_config: str, tmp_path: Path) -> None:
    """Test that we abort for older versions."""
    backup_file_path = tmp_path / "backup_from_future.tar"
    restore_file_path = tmp_path / ".HA_RESTORE"

    # Set up restore file to point to a file within the temporary directory
    restore_config = json.loads(
        get_fixture_path(f"core/backup_restore/{restore_config}", None).read_text(
            encoding="utf-8"
        )
    )
    restore_config["path"] = backup_file_path.as_posix()
    restore_file_path.write_text(json.dumps(restore_config), encoding="utf-8")
    assert restore_file_path.exists()

    get_fixture_path("core/backup_restore/backup_from_future.tar", None).copy_into(
        tmp_path
    )

    with (
        pytest.raises(
            ValueError,
            match=(
                "You need at least Home Assistant version"
                " 9999.99.99 to restore this backup"
            ),
        ),
    ):
        assert backup_restore.restore_backup(tmp_path.as_posix()) is True
    assert restore_result_file_content(tmp_path) == {
        "error": (
            "You need at least Home Assistant version 9999.99.99 to restore this backup"
        ),
        "error_type": "ValueError",
        "success": False,
    }


@pytest.mark.parametrize(
    ("backup", "password"),
    [
        ("backup_with_database.tar", None),
        ("backup_with_database_protected_v2.tar", "hunter2"),
        ("backup_with_database_protected_v3.tar", "hunter2"),
    ],
)
@pytest.mark.parametrize(
    (
        "restore_backup_content",
        "expected_kept_files",
        "expected_restored_files",
        "expected_directories_after_restore",
    ),
    [
        (
            backup_restore.RestoreBackupFileContent(
                backup_file_path=None,
                password=None,
                remove_after_restore=False,
                restore_database=True,
                restore_homeassistant=True,
            ),
            {"backups/test.tar"},
            {"home-assistant_v2.db", "home-assistant_v2.db-wal"},
            {"backups"},
        ),
        (
            backup_restore.RestoreBackupFileContent(
                backup_file_path=None,
                password=None,
                restore_database=False,
                remove_after_restore=False,
                restore_homeassistant=True,
            ),
            {"backups/test.tar", "home-assistant_v2.db", "home-assistant_v2.db-wal"},
            set(),
            {"backups"},
        ),
        (
            backup_restore.RestoreBackupFileContent(
                backup_file_path=None,
                password=None,
                restore_database=True,
                remove_after_restore=False,
                restore_homeassistant=False,
            ),
            {".HA_RESTORE", ".HA_VERSION", "backups/test.tar"},
            {"home-assistant_v2.db", "home-assistant_v2.db-wal"},
            {"backups", "tmp_backups", "www"},
        ),
    ],
)
def test_restore_backup(
    backup: str,
    password: str | None,
    restore_backup_content: backup_restore.RestoreBackupFileContent,
    expected_kept_files: set[str],
    expected_restored_files: set[str],
    expected_directories_after_restore: set[str],
    tmp_path: Path,
) -> None:
    """Test restoring a backup.

    This includes checking that expected files are kept, restored, and
    that we are cleaning up the current configuration directory.
    """
    backup_file_path = tmp_path / "backups" / "test.tar"

    def get_files(path: Path) -> set[str]:
        """Get all files under path."""
        return {str(f.relative_to(path)) for f in path.rglob("*")}

    existing_dirs = {
        "backups",
        "tmp_backups",
        "www",
    }
    existing_files = {
        ".HA_RESTORE",
        ".HA_VERSION",
        "home-assistant_v2.db",
        "home-assistant_v2.db-wal",
    }

    for d in existing_dirs:
        (tmp_path / d).mkdir(exist_ok=True)
    for f in existing_files:
        (tmp_path / f).write_text("before_restore")

    get_fixture_path(f"core/backup_restore/{backup}", None).copy(backup_file_path)

    files_before_restore = get_files(tmp_path)
    assert files_before_restore == {
        ".HA_RESTORE",
        ".HA_VERSION",
        "backups",
        "backups/test.tar",
        "home-assistant_v2.db",
        "home-assistant_v2.db-wal",
        "tmp_backups",
        "www",
    }
    kept_files_data = {}
    for file in expected_kept_files:
        kept_files_data[file] = (tmp_path / file).read_bytes()

    restore_backup_content.backup_file_path = backup_file_path
    restore_backup_content.password = password

    with (
        mock.patch(
            "homeassistant.backup_restore.restore_backup_file_content",
            return_value=restore_backup_content,
        ),
    ):
        assert backup_restore.restore_backup(tmp_path.as_posix()) is True

    files_after_restore = get_files(tmp_path)
    assert (
        files_after_restore
        == {".HA_RESTORE_RESULT"}
        | expected_kept_files
        | expected_restored_files
        | expected_directories_after_restore
    )

    for d in expected_directories_after_restore:
        assert (tmp_path / d).is_dir()
    for file in expected_kept_files:
        assert (tmp_path / file).read_bytes() == kept_files_data[file]
    for file in expected_restored_files:
        assert (tmp_path / file).read_bytes() == b"restored_from_backup"

    assert restore_result_file_content(tmp_path) == {
        "error": None,
        "error_type": None,
        "success": True,
    }


def test_restore_backup_rejects_unsafe_files(tmp_path: Path) -> None:
    """Test that a backup with unsafe paths is rejected."""
    backup_file_path = tmp_path / "backups" / "test.tar"
    backup_file_path.parent.mkdir()
    get_fixture_path(
        "core/backup_restore/malicious_backup_with_database.tar", None
    ).copy(backup_file_path)

    with (
        tarfile.open(backup_file_path, "r") as outer_tar,
        tarfile.open(
            fileobj=outer_tar.extractfile("homeassistant.tar.gz"), mode="r|gz"
        ) as inner_tar,
    ):
        member_names = {member.name for member in inner_tar.getmembers()}
        assert member_names == {
            ".",
            "../bad_file_with_parent_link",
            "/bad_absolute_file",
            "data",
            "data/home-assistant_v2.db",
            "data/home-assistant_v2.db-wal",
        }

    with (
        mock.patch(
            "homeassistant.backup_restore.restore_backup_file_content",
            return_value=backup_restore.RestoreBackupFileContent(
                backup_file_path=backup_file_path,
                password=None,
                remove_after_restore=False,
                restore_database=True,
                restore_homeassistant=True,
            ),
        ),
        pytest.raises(tarfile.FilterError),
    ):
        backup_restore.restore_backup(tmp_path.as_posix())

    result = restore_result_file_content(tmp_path)
    assert result is not None
    assert result["success"] is False
    assert result["error_type"] in {"AbsolutePathError", "OutsideDestinationError"}


def _tar_member(
    name: str, *, data: bytes = b"", linkname: str | None = None
) -> tuple[tarfile.TarInfo, bytes | None]:
    """Return a tar member and its data."""
    info = tarfile.TarInfo(name=name)
    if linkname is not None:
        info.type = tarfile.SYMTYPE
        info.linkname = linkname
        return info, None
    info.size = len(data)
    return info, data


BACKUP_JSON = json.dumps(
    {"homeassistant": {"version": "0.0.0"}, "compressed": False}
).encode()


@pytest.mark.parametrize(
    ("members", "missing_member"),
    [
        pytest.param([], "backup.json", id="no_backup_json"),
        pytest.param(
            [_tar_member("./backup.json", linkname="/etc/passwd")],
            "backup.json",
            id="backup_json_symlink",
        ),
        pytest.param(
            [_tar_member("./backup.json", data=BACKUP_JSON)],
            "homeassistant.tar",
            id="no_homeassistant_tar",
        ),
        pytest.param(
            [
                _tar_member("./backup.json", data=BACKUP_JSON),
                _tar_member("homeassistant.tar", linkname="/etc/passwd"),
            ],
            "homeassistant.tar",
            id="homeassistant_tar_absolute_symlink",
        ),
        pytest.param(
            [
                _tar_member("./backup.json", data=BACKUP_JSON),
                _tar_member("other.tar", data=b"not a tar"),
                _tar_member("homeassistant.tar", linkname="other.tar"),
            ],
            "homeassistant.tar",
            id="homeassistant_tar_relative_symlink",
        ),
        pytest.param(
            [
                _tar_member("./backup.json", data=BACKUP_JSON),
                # Would escape the destination if the outer tar was extracted
                _tar_member("pwn", linkname="/tmp"),  # noqa: S108
                _tar_member("pwn/ha_escape_target", data=b"pwned"),
            ],
            "homeassistant.tar",
            id="outer_symlink_escape",
        ),
    ],
)
def test_restore_backup_rejects_invalid_outer_members(
    members: list[tuple[tarfile.TarInfo, bytes | None]],
    missing_member: str,
    tmp_path: Path,
) -> None:
    """Test only regular files are read from the outer backup tar."""
    backup_file_path = tmp_path / "backups" / "test.tar"
    backup_file_path.parent.mkdir()

    with tarfile.open(backup_file_path, "w") as tar:
        for info, data in members:
            tar.addfile(info, BytesIO(data) if data is not None else None)

    with (
        mock.patch(
            "homeassistant.backup_restore.restore_backup_file_content",
            return_value=backup_restore.RestoreBackupFileContent(
                backup_file_path=backup_file_path,
                password=None,
                remove_after_restore=False,
                restore_database=True,
                restore_homeassistant=True,
            ),
        ),
        pytest.raises(ValueError, match=f"Backup does not contain {missing_member}"),
    ):
        backup_restore.restore_backup(tmp_path.as_posix())

    assert restore_result_file_content(tmp_path) == {
        "error": f"Backup does not contain {missing_member}",
        "error_type": "ValueError",
        "success": False,
    }
    assert not Path("/tmp/ha_escape_target").exists()  # noqa: S108


def _inner_member(
    name: str,
    *,
    data: bytes = b"",
    member_type: bytes = tarfile.REGTYPE,
    linkname: str = "",
) -> tuple[tarfile.TarInfo, bytes | None]:
    """Return a member of the inner Home Assistant tar and its data."""
    info = tarfile.TarInfo(name=name)
    info.type = member_type
    info.linkname = linkname
    if member_type != tarfile.REGTYPE:
        info.mode = 0o755
        return info, None
    info.size = len(data)
    return info, data


def _restore_inner_members(
    config_dir: Path,
    members: list[tuple[tarfile.TarInfo, bytes | None]],
    *,
    restore_homeassistant: bool = True,
) -> None:
    """Restore a backup with the given members in its Home Assistant tar."""
    inner = BytesIO()
    with tarfile.open(fileobj=inner, mode="w") as tar:
        for info, data in members:
            tar.addfile(info, BytesIO(data) if data is not None else None)

    backup_file_path = config_dir / "backups" / "test.tar"
    backup_file_path.parent.mkdir()
    with tarfile.open(backup_file_path, "w") as tar:
        for info, data in (
            _tar_member("./backup.json", data=BACKUP_JSON),
            _tar_member("./homeassistant.tar", data=inner.getvalue()),
        ):
            tar.addfile(info, BytesIO(data))

    with mock.patch(
        "homeassistant.backup_restore.restore_backup_file_content",
        return_value=backup_restore.RestoreBackupFileContent(
            backup_file_path=backup_file_path,
            password=None,
            remove_after_restore=False,
            restore_database=True,
            restore_homeassistant=restore_homeassistant,
        ),
    ):
        backup_restore.restore_backup(config_dir.as_posix())


@pytest.fixture
def extract_parent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Return the folder holding the temporary directory used for extraction."""
    parent = tmp_path / "extract"
    parent.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(parent))
    return parent


@pytest.mark.parametrize(
    ("links", "error"),
    [
        pytest.param(
            [("data/hl", tarfile.LNKTYPE, "../../victim")],
            tarfile.LinkOutsideDestinationError,
            id="relative",
        ),
        pytest.param(
            [("data/hl", tarfile.LNKTYPE, "{victim}")],
            tarfile.AbsoluteLinkError,
            id="absolute",
        ),
        pytest.param(
            [
                ("data/sym", tarfile.SYMTYPE, "../../../victim"),
                ("data/hl", tarfile.LNKTYPE, "data/sym"),
            ],
            tarfile.LinkOutsideDestinationError,
            id="through_symlink",
        ),
    ],
)
def test_restore_backup_rejects_hardlink_outside(
    links: list[tuple[str, bytes, str]],
    error: type[tarfile.FilterError],
    extract_parent: Path,
    tmp_path: Path,
) -> None:
    """Test that a hard link to outside the destination is rejected.

    A regular file of the same name would otherwise overwrite the link target.
    """
    victim = extract_parent / "victim"
    victim.write_text("original")
    config_dir = tmp_path / "config"
    config_dir.mkdir()

    with pytest.raises(error):
        _restore_inner_members(
            config_dir,
            [
                _inner_member("data", member_type=tarfile.DIRTYPE),
                *(
                    _inner_member(
                        name,
                        member_type=member_type,
                        linkname=linkname.format(victim=victim),
                    )
                    for name, member_type, linkname in links
                ),
                _inner_member("data/hl", data=b"overwritten"),
            ],
        )

    assert victim.read_text() == "original"
    assert not (config_dir / "hl").exists()
    result = restore_result_file_content(config_dir)
    assert result is not None
    assert result["success"] is False
    assert result["error_type"] == error.__name__


def test_restore_backup_hardlink_parent_through_symlink_stays_inside(
    extract_parent: Path, tmp_path: Path
) -> None:
    """Test that a hard link target is normalized before it is checked and used.

    As given, dir/../victim leaves the destination through the symlink, while
    its normalized form is a file inside of the destination.
    """
    victim = extract_parent / "victim"
    victim.write_text("original")
    config_dir = tmp_path / "config"
    config_dir.mkdir()

    _restore_inner_members(
        config_dir,
        [
            _inner_member("data", member_type=tarfile.DIRTYPE),
            _inner_member("victim", data=b"inside"),
            _inner_member("dir", member_type=tarfile.SYMTYPE, linkname=".."),
            _inner_member(
                "data/hl", member_type=tarfile.LNKTYPE, linkname="dir/../victim"
            ),
            _inner_member("data/hl", data=b"overwritten"),
        ],
    )

    assert victim.read_text() == "original"
    assert (config_dir / "hl").read_text() == "overwritten"


def test_restore_backup_keeps_internal_hardlink(tmp_path: Path) -> None:
    """Test that a hard link between files of the backup still restores."""
    _restore_inner_members(
        tmp_path,
        [
            _inner_member("data", member_type=tarfile.DIRTYPE),
            _inner_member("data/dir/file", data=b"content"),
            _inner_member(
                "data/hardlink", member_type=tarfile.LNKTYPE, linkname="data/dir/file"
            ),
        ],
    )

    assert (tmp_path / "dir" / "file").read_text() == "content"
    assert (tmp_path / "hardlink").read_text() == "content"
    assert restore_result_file_content(tmp_path) == {
        "error": None,
        "error_type": None,
        "success": True,
    }


@pytest.mark.parametrize(
    ("restore_homeassistant", "name", "member_type", "kind"),
    [
        pytest.param(True, "data", tarfile.SYMTYPE, "folder", id="data_symlink"),
        pytest.param(True, "data", tarfile.REGTYPE, "folder", id="data_file"),
        pytest.param(True, "data", tarfile.FIFOTYPE, "folder", id="data_fifo"),
        pytest.param(
            False, "data", tarfile.SYMTYPE, "folder", id="database_only_data_symlink"
        ),
        pytest.param(
            False,
            "data/home-assistant_v2.db",
            tarfile.SYMTYPE,
            "file",
            id="database_symlink",
        ),
        pytest.param(
            False,
            "data/home-assistant_v2.db-wal",
            tarfile.SYMTYPE,
            "file",
            id="database_wal_symlink",
        ),
        pytest.param(
            False,
            "data/home-assistant_v2.db",
            tarfile.FIFOTYPE,
            "file",
            id="database_fifo",
        ),
        pytest.param(
            False,
            "data/home-assistant_v2.db",
            tarfile.DIRTYPE,
            "file",
            id="database_folder",
        ),
    ],
)
def test_restore_backup_rejects_unexpected_entry(
    restore_homeassistant: bool,
    name: str,
    member_type: bytes,
    kind: str,
    tmp_path: Path,
) -> None:
    """Test that restore rejects an entry it reads having the wrong type."""
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "leaked.txt").write_text("secret")
    (outside / "home-assistant_v2.db").write_text("secret")
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    (config_dir / "home-assistant_v2.db").write_text("before_restore")
    (config_dir / "configuration.yaml").write_text("before_restore")
    entry = name.removeprefix("data/")

    with pytest.raises(
        ValueError, match=f"Backup entry {entry} must be a regular {kind}"
    ):
        _restore_inner_members(
            config_dir,
            [
                _inner_member(
                    name,
                    member_type=member_type,
                    linkname=str(outside / "home-assistant_v2.db"),
                )
            ],
            restore_homeassistant=restore_homeassistant,
        )

    assert (config_dir / "home-assistant_v2.db").read_text() == "before_restore"
    assert (config_dir / "configuration.yaml").read_text() == "before_restore"
    assert not (config_dir / "leaked.txt").exists()
    assert restore_result_file_content(config_dir) == {
        "error": f"Backup entry {entry} must be a regular {kind}",
        "error_type": "ValueError",
        "success": False,
    }


@pytest.mark.parametrize(("remove_after_restore"), [True, False])
def test_remove_backup_file_after_restore(
    remove_after_restore: bool, tmp_path: Path
) -> None:
    """Test removing a backup file after restore."""
    backup_file_path = tmp_path / "backups" / "test.tar"
    backup_file_path.parent.mkdir()
    get_fixture_path("core/backup_restore/backup_with_database.tar", None).copy(
        backup_file_path
    )

    with (
        mock.patch(
            "homeassistant.backup_restore.restore_backup_file_content",
            return_value=backup_restore.RestoreBackupFileContent(
                backup_file_path=backup_file_path,
                password=None,
                remove_after_restore=remove_after_restore,
                restore_database=True,
                restore_homeassistant=True,
            ),
        ),
    ):
        assert backup_restore.restore_backup(tmp_path.as_posix()) is True
    assert backup_file_path.exists() == (not remove_after_restore)
    assert restore_result_file_content(tmp_path) == {
        "error": None,
        "error_type": None,
        "success": True,
    }
