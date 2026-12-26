"""Write the archive of a backup.

This file is run in a separate process, see async_write_archive in util.py. It imports
nothing from Home Assistant, so the process starts fast and needs little memory.
"""

import io
import json
from pathlib import Path, PurePath
import sys
import tarfile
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


if __name__ == "__main__":
    try:
        write_archive(**json.load(sys.stdin.buffer))
    except (OSError, SecureTarError, tarfile.TarError) as err:
        sys.exit(f"{err} ({err.__class__.__name__})")
