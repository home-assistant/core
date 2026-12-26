"""File utility functions."""

import logging
import os
from pathlib import Path
import tempfile

from atomicwrites import AtomicWriter

from homeassistant.exceptions import HomeAssistantError

_LOGGER = logging.getLogger(__name__)


class WriteError(HomeAssistantError):
    """Error writing the data."""


def safe_join_path(
    base: str | Path, *parts: str, allow_symlinks_outside: bool = False
) -> Path:
    """Join parts to the absolute base and return the resolved path.

    Raises a ValueError if the path is outside base or contains a NUL character.
    This does blocking I/O. With allow_symlinks_outside, symlinks are not resolved
    and may point outside base, and no I/O is done.
    """
    if any("\0" in os.fspath(value) for value in (base, *parts)):
        raise ValueError("The path contains a NUL character")
    if not os.path.isabs(base):
        raise ValueError("The base folder must be an absolute path")
    if allow_symlinks_outside:
        base_path = Path(os.path.normpath(base))
        path = Path(os.path.normpath(base_path.joinpath(*parts)))
    else:
        base_path = Path(base).resolve()
        path = base_path.joinpath(*parts).resolve()
    if not path.is_relative_to(base_path):
        raise ValueError("The path is outside the base folder")
    return path


def write_utf8_file_atomic(
    filename: str, utf8_data: bytes | str, private: bool = False, mode: str = "w"
) -> None:
    """Write a file and rename it into place using atomicwrites.

    Writes all or nothing.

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
            filename, mode=mode, overwrite=True, encoding=encoding
        ).open() as fdesc:
            if not private:
                os.fchmod(fdesc.fileno(), 0o644)
            fdesc.write(utf8_data)
    except OSError as error:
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
