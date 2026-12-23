"""Home Assistant module to handle restoring backups."""

from collections.abc import Iterable
from dataclasses import dataclass
import json
import logging
import os
from pathlib import Path
import shutil
import sys
import tarfile
from tempfile import TemporaryDirectory
from typing import IO, TYPE_CHECKING

from awesomeversion import AwesomeVersion
import securetar

from .const import __version__ as HA_VERSION

RESTORE_BACKUP_FILE = ".HA_RESTORE"
RESTORE_BACKUP_RESULT_FILE = ".HA_RESTORE_RESULT"
KEEP_BACKUPS = ("backups",)
KEEP_DATABASE = (
    "home-assistant_v2.db",
    "home-assistant_v2.db-wal",
)


_LOGGER = logging.getLogger(__name__)


@dataclass
class RestoreBackupFileContent:
    """Definition for restore backup file content."""

    backup_file_path: Path
    password: str | None
    remove_after_restore: bool
    restore_database: bool
    restore_homeassistant: bool


def restore_backup_file_content(config_dir: Path) -> RestoreBackupFileContent | None:
    """Return the contents of the restore backup file."""
    instruction_path = config_dir.joinpath(RESTORE_BACKUP_FILE)
    try:
        instruction_content = json.loads(instruction_path.read_text(encoding="utf-8"))
        return RestoreBackupFileContent(
            backup_file_path=Path(instruction_content["path"]),
            password=instruction_content["password"],
            remove_after_restore=instruction_content["remove_after_restore"],
            restore_database=instruction_content["restore_database"],
            restore_homeassistant=instruction_content["restore_homeassistant"],
        )
    except FileNotFoundError:
        return None
    except (KeyError, json.JSONDecodeError) as err:
        _write_restore_result_file(config_dir, False, err)
        return None
    finally:
        # Always remove the backup instruction file to prevent a boot loop
        instruction_path.unlink(missing_ok=True)


def _clear_configuration_directory(config_dir: Path, keep: Iterable[str]) -> None:
    """Delete all files and directories in the config dir.

    Entries in the keep list are preserved.
    """
    keep_paths = [config_dir.joinpath(path) for path in keep]
    entries_to_remove = sorted(
        entry for entry in config_dir.iterdir() if entry not in keep_paths
    )

    for entry in entries_to_remove:
        entrypath = config_dir.joinpath(entry)

        if entrypath.is_file():
            entrypath.unlink()
        elif entrypath.is_dir():
            shutil.rmtree(entrypath)


def _extract_member(
    tar: tarfile.TarFile, members: dict[str, tarfile.TarInfo], name: str
) -> IO[bytes]:
    """Return a stream reading a member of the outer backup tar."""
    if (member := members.get(name)) is None or not member.isfile():
        raise ValueError(f"Backup does not contain {name}")
    fileobj = tar.extractfile(member)
    if TYPE_CHECKING:
        assert fileobj is not None
    return fileobj


def _backup_tar_filter(member: tarfile.TarInfo, dest_path: str) -> tarfile.TarInfo:
    """Filter backup tar members on extraction.

    Applies tarfile.tar_filter, which keeps ownership and permissions, and
    additionally rejects hard links to a target outside of the destination.
    """
    filtered = tarfile.tar_filter(member, dest_path)
    if not member.islnk():
        return filtered

    # Depending on the Python version, data_filter checks the link target as
    # given or normalized. Normalize first so it checks what gets extracted.
    linkname = os.path.normpath(member.linkname)
    # Only called for its link target check, tar_filter has none
    tarfile.data_filter(member.replace(linkname=linkname, deep=False), dest_path)
    return filtered.replace(linkname=linkname, deep=False)


def _reject_unexpected_entries(
    path: Path, *, files: Iterable[str] = (), folders: Iterable[str] = ()
) -> None:
    """Raise if an entry read from an extracted backup has the wrong type.

    Entries may be missing, but must not be a symlink or a special file.
    """
    for names, kind, is_kind in (
        (files, "file", Path.is_file),
        (folders, "folder", Path.is_dir),
    ):
        for name in names:
            entry = path / name
            if entry.exists(follow_symlinks=False) and not is_kind(
                entry, follow_symlinks=False
            ):
                raise ValueError(f"Backup entry {name} must be a regular {kind}")


def _extract_backup(
    config_dir: Path,
    restore_content: RestoreBackupFileContent,
) -> None:
    """Extract the backup file to the config directory."""
    with (
        TemporaryDirectory() as tempdir,
        securetar.SecureTarArchive(
            restore_content.backup_file_path,
            mode="r",
        ) as ostf,
    ):
        # Member names may or may not have a leading "./"
        members = {
            os.path.normpath(member.name): member for member in ostf.tar.getmembers()
        }
        backup_meta = json.load(_extract_member(ostf.tar, members, "backup.json"))

        if (
            backup_meta_version := AwesomeVersion(
                backup_meta["homeassistant"]["version"]
            )
        ) > HA_VERSION:
            raise ValueError(
                f"You need at least Home Assistant version"
                f" {backup_meta_version} to restore this backup"
            )

        with securetar.SecureTarFile(
            fileobj=_extract_member(
                ostf.tar,
                members,
                f"homeassistant.tar{'.gz' if backup_meta['compressed'] else ''}",
            ),
            gzip=backup_meta["compressed"],
            password=restore_content.password,
        ) as istf:
            # The filter rejects path traversal, absolute names and hard links
            # to outside of the folder, aborting restore of potentially crafted
            # backups.
            istf.extractall(
                path=Path(tempdir, "homeassistant"),
                filter=_backup_tar_filter,
            )
            # A symlink in place of the data folder would be followed
            _reject_unexpected_entries(
                Path(tempdir, "homeassistant"), folders=("data",)
            )
            if restore_content.restore_homeassistant:
                keep = list(KEEP_BACKUPS)
                if not restore_content.restore_database:
                    keep.extend(KEEP_DATABASE)
                _clear_configuration_directory(config_dir, keep)
                shutil.copytree(
                    Path(tempdir, "homeassistant", "data"),
                    config_dir,
                    dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns(*(keep)),
                    ignore_dangling_symlinks=True,
                )
            elif restore_content.restore_database:
                # Symlinks would be followed and special files can block reads
                _reject_unexpected_entries(
                    Path(tempdir, "homeassistant", "data"), files=KEEP_DATABASE
                )
                for entry in KEEP_DATABASE:
                    entrypath = config_dir / entry

                    if entrypath.is_file():
                        entrypath.unlink()
                    elif entrypath.is_dir():
                        shutil.rmtree(entrypath)

                for entry in KEEP_DATABASE:
                    shutil.copy(
                        Path(tempdir, "homeassistant", "data", entry),
                        config_dir,
                    )


def _write_restore_result_file(
    config_dir: Path, success: bool, error: Exception | None
) -> None:
    """Write the restore result file."""
    result_path = config_dir.joinpath(RESTORE_BACKUP_RESULT_FILE)
    result_path.write_text(
        json.dumps(
            {
                "success": success,
                "error": str(error) if error else None,
                "error_type": str(type(error).__name__) if error else None,
            }
        ),
        encoding="utf-8",
    )


def restore_backup(config_dir_path: str) -> bool:
    """Restore the backup file if any.

    Returns True if a restore backup file was found and restored, False otherwise.
    """
    config_dir = Path(config_dir_path)
    if not (restore_content := restore_backup_file_content(config_dir)):
        return False

    logging.basicConfig(stream=sys.stdout, level=logging.INFO)
    backup_file_path = restore_content.backup_file_path
    _LOGGER.info("Restoring %s", backup_file_path)
    try:
        _extract_backup(
            config_dir=config_dir,
            restore_content=restore_content,
        )
    except FileNotFoundError as err:
        file_not_found = ValueError(f"Backup file {backup_file_path} does not exist")
        _write_restore_result_file(config_dir, False, file_not_found)
        raise file_not_found from err
    except Exception as err:
        _write_restore_result_file(config_dir, False, err)
        raise
    else:
        _write_restore_result_file(config_dir, True, None)
    if restore_content.remove_after_restore:
        backup_file_path.unlink(missing_ok=True)
    _LOGGER.info("Restore complete, restarting")
    return True
