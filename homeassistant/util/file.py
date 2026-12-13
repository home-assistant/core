"""File utility functions."""

import logging
import os
import stat
import tempfile

from atomicwrites import AtomicWriter

from homeassistant.exceptions import HomeAssistantError

_LOGGER = logging.getLogger(__name__)


class WriteError(HomeAssistantError):
    """Error writing the data."""


def write_utf8_file_atomic(
    filename: str,
    utf8_data: bytes | str,
    private: bool = False,
    mode: str = "w",
    *,
    overwrite: bool = True,
) -> None:
    """Write a file atomically using atomicwrites.

    Writes all or nothing. With overwrite disabled, an existing destination
    raises FileExistsError.

    This function uses fsync under the hood. It should
    only be used to write mission critical files as
    fsync can block for a few seconds or longer is the
    disk is busy.

    Using this function frequently will significantly
    negatively impact performance.
    """
    encoding = "utf-8" if "b" not in mode else None
    try:
        with AtomicWriter(  # type: ignore[call-arg]  # atomicwrites-stubs is outdated, encoding is a valid kwarg
            filename, mode=mode, overwrite=overwrite, encoding=encoding
        ).open() as fdesc:
            if not private:
                os.fchmod(fdesc.fileno(), 0o644)
            fdesc.write(utf8_data)
    except OSError as error:
        if not overwrite and isinstance(error, FileExistsError):
            raise
        raise WriteError(f"Saving file {filename} failed: {error}") from error


def write_utf8_file(
    filename: str, utf8_data: bytes | str, private: bool = False, mode: str = "w"
) -> None:
    """Write a file and rename it into place.

    Writes all or nothing.
    """
    tmp_filename = ""
    encoding = "utf-8" if "b" not in mode else None
    try:
        # Modern versions of Python tempfile create this file with mode 0o600
        with tempfile.NamedTemporaryFile(
            mode=mode, encoding=encoding, dir=os.path.dirname(filename), delete=False
        ) as fdesc:
            fdesc.write(utf8_data)
            tmp_filename = fdesc.name
            if not private:
                os.fchmod(fdesc.fileno(), 0o644)
        os.replace(tmp_filename, filename)
    except OSError as error:
        raise WriteError(f"Saving file {filename} failed: {error}") from error
    finally:
        if os.path.exists(tmp_filename):
            try:
                os.remove(tmp_filename)
            except OSError as err:
                # If we are cleaning up then something else went wrong, so
                # we should suppress likely follow-on errors in the cleanup
                _LOGGER.error(
                    "File replacement cleanup failed for %s while saving %s: %s",
                    tmp_filename,
                    filename,
                    err,
                )


def move_file_if_unchanged(path: str, backup: str, snapshot: os.stat_result) -> bool:
    """Move a regular file if it still matches the supplied lstat snapshot.

    The caller supplies a unique backup path. If a replacement wins the race
    with rename, link it back only if the original path is still free. Keep
    the backup in case the original path is replaced again after linking.
    """
    if not stat.S_ISREG(snapshot.st_mode):
        return False

    current = os.stat(path, follow_symlinks=False)
    if (
        current.st_dev,
        current.st_ino,
        current.st_ctime_ns,
        current.st_mtime_ns,
    ) != (
        snapshot.st_dev,
        snapshot.st_ino,
        snapshot.st_ctime_ns,
        snapshot.st_mtime_ns,
    ):
        return False

    os.rename(path, backup)
    moved = os.stat(backup, follow_symlinks=False)
    # Rename changes ctime.
    if (moved.st_dev, moved.st_ino, moved.st_mtime_ns) == (
        current.st_dev,
        current.st_ino,
        current.st_mtime_ns,
    ):
        return True

    try:
        os.link(backup, path, follow_symlinks=False)
    except OSError:
        _LOGGER.warning(
            "File %s changed during rename and was preserved as %s",
            path,
            backup,
            exc_info=True,
        )
    return False
