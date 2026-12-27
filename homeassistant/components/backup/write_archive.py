"""Write the archive of a backup.

This file is run in a separate process, see async_write_archive in util.py. It imports
nothing from Home Assistant, so the process starts fast and needs little memory.
"""

from contextlib import suppress
import io
import json
import os
from pathlib import Path, PurePath
import select
import signal
import sys
import tarfile
import threading
import time

from securetar import SecureTarArchive, SecureTarError, atomic_contents_add


def write_archive(
    *,
    backup_json: str,
    bufsize: int,
    config_dir: str,
    create_version: int,
    excludes: list[str],
    password: str | None,
    tar_file_path: str,
) -> None:
    """Write the archive."""

    def is_excluded_by_filter(path: PurePath) -> bool:
        """Filter to filter excludes."""
        # The home assistant core configuration directory is added as "data"
        # in the tar file, so we need to prefix that path to the filters.
        return any(path.full_match(f"data/{exclude}") for exclude in excludes)

    with SecureTarArchive(
        Path(tar_file_path),
        "w",
        bufsize=bufsize,
        create_version=create_version,
        password=password,
    ) as outer_secure_tarfile:
        raw_bytes = backup_json.encode()
        fileobj = io.BytesIO(raw_bytes)
        tar_info = tarfile.TarInfo(name="./backup.json")
        tar_info.size = len(raw_bytes)
        tar_info.mtime = int(time.time())
        outer_secure_tarfile.tar.addfile(tar_info, fileobj=fileobj)
        with outer_secure_tarfile.create_tar(
            "./homeassistant.tar.gz",
            gzip=True,
        ) as core_tar:
            atomic_contents_add(
                tar_file=core_tar,
                origin_path=Path(config_dir),
                file_filter=is_excluded_by_filter,
                arcname="data",
            )


def exit_with_home_assistant(tar_file_path: str) -> None:
    """Exit when Home Assistant is gone, nothing would use the archive.

    Until then, renew its time every minute, see _remove_partial_archives in util.py.
    """
    # Home Assistant sends nothing more, so this waits until its end of stdin is closed.
    while not select.select([sys.stdin], [], [], 60)[0]:
        # Writing isn't enough, a network share may only show other computers that the
        # file changed when it's closed.
        with suppress(OSError):
            os.utime(tar_file_path)
    os._exit(1)


if __name__ == "__main__":
    # Home Assistant gets these signals as well, and waits for the backup when it stops.
    for signal_number in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
        signal.signal(signal_number, signal.SIG_IGN)
    arguments = json.loads(sys.stdin.buffer.readline())
    threading.Thread(
        target=exit_with_home_assistant, args=(arguments["tar_file_path"],), daemon=True
    ).start()
    try:
        write_archive(**arguments)
    except (OSError, SecureTarError, tarfile.TarError) as err:
        sys.exit(f"{err} ({err.__class__.__name__})")
