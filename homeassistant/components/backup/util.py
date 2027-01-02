"""Local backup support for Core and Container installations."""

import asyncio
from collections.abc import AsyncIterator, Callable, Coroutine
from contextlib import suppress
import copy
from dataclasses import dataclass, replace
from io import BytesIO
import json
from pathlib import Path, PurePath, PureWindowsPath
from queue import SimpleQueue
import sys
import tarfile
import threading
from typing import IO, TYPE_CHECKING, Any, cast
from uuid import uuid4

import aiohttp
from securetar import (
    InvalidPasswordError,
    SecureTarArchive,
    SecureTarError,
    SecureTarFile,
    SecureTarReadError,
    SecureTarRootKeyContext,
    get_archive_max_ciphertext_size,
)

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util
from homeassistant.util.async_iterator import (
    Abort,
    AsyncIteratorReader,
    AsyncIteratorWriter,
)
from homeassistant.util.json import JsonObjectType, json_loads_object

from .const import (
    BUF_SIZE,
    LOCAL_BACKUP_DIR,
    LOGGER,
    PARTIAL_ARCHIVE,
    PARTIAL_ARCHIVE_MARKER,
    SECURETAR_CREATE_VERSION,
    TEMP_BACKUP_DIR,
)
from .models import (
    AddonInfo,
    AgentBackup,
    BackupReaderWriterError,
    Folder,
    InvalidBackupFilename,
)


class DecryptError(HomeAssistantError):
    """Error during decryption."""

    _message = "Unexpected error during decryption."


class EncryptError(HomeAssistantError):
    """Error during encryption."""

    _message = "Unexpected error during encryption."


class UnsupportedSecureTarVersion(DecryptError):
    """Unsupported securetar version."""

    _message = "Unsupported securetar version."


class IncorrectPassword(DecryptError):
    """Invalid password or corrupted backup."""

    _message = "Invalid password or corrupted backup."


class BackupEmpty(DecryptError):
    """No tar files found in the backup."""

    _message = "No tar files found in the backup."


def make_backup_dir(path: Path) -> None:
    """Create a backup directory if it does not exist."""
    path.mkdir(exist_ok=True)


async def async_write_archive(
    hass: HomeAssistant,
    tar_file_path: Path,
    *,
    backup_json: str,
    excludes: list[str],
    password: str | None,
) -> None:
    """Write the archive of a backup.

    Only a complete archive gets the name of a backup, whatever is killed.
    """
    config_dir = Path(hass.config.path())
    temp_dir = config_dir / TEMP_BACKUP_DIR
    # Each archive has its own name, so a process which didn't stop can't change it.
    archive_id = uuid4().hex
    partial_path = tar_file_path.with_name(PARTIAL_ARCHIVE.replace("*", archive_id))
    marker_path = None
    if partial_path.parent != temp_dir:
        marker_path = temp_dir / PARTIAL_ARCHIVE_MARKER.replace("*", archive_id)
    arguments = {
        "backup_json": backup_json,
        "bufsize": BUF_SIZE,
        "config_dir": str(config_dir),
        "create_version": SECURETAR_CREATE_VERSION,
        "excludes": excludes,
        "password": password,
        "tar_file_path": str(partial_path),
    }

    def create() -> None:
        """Remove the archives which were left behind, and create this one."""
        remove_partial_archives(config_dir)
        partial_path.touch()
        if marker_path:
            # Only a later clean-up needs the marker, so the backup goes on without it.
            with suppress(OSError):
                make_backup_dir(temp_dir)
                marker_path.touch()

    def complete() -> None:
        """Give the archive the name of its backup."""
        partial_path.replace(tar_file_path)
        if marker_path:
            with suppress(OSError):
                marker_path.unlink()

    def remove() -> None:
        """Remove this archive."""
        with suppress(OSError):
            partial_path.unlink()
            if marker_path:
                marker_path.unlink()

    job = hass.async_add_executor_job(create)
    try:
        await asyncio.shield(job)
        await _async_run_write_archive(arguments)
        job = hass.async_add_executor_job(complete)
        await asyncio.shield(job)
    except BaseException:
        # A clean-up which is still running could remove the archive of the next backup.
        await asyncio.wait([job])
        await hass.async_add_executor_job(remove)
        raise


def remove_partial_archives(config_dir: Path) -> None:
    """Remove the incomplete archives of this installation.

    Others can write to backups as well, so an archive there is only removed if it has
    a marker in tmp_backups.
    """
    temp_dir = config_dir / TEMP_BACKUP_DIR
    for path in temp_dir.glob(PARTIAL_ARCHIVE):
        with suppress(OSError):
            path.unlink()
    for marker_path in temp_dir.glob(PARTIAL_ARCHIVE_MARKER):
        # The marker stays if the archive isn't found, backups may not be mounted now.
        with suppress(OSError):
            (config_dir / LOCAL_BACKUP_DIR / marker_path.stem).unlink()
            marker_path.unlink()


async def _async_run_write_archive(arguments: dict[str, Any]) -> None:
    """Write an archive in a separate process.

    A process loses all its locks on a file when it closes the file. If this process
    read the config dir, SQLite would lose its locks on the databases which are open.
    """
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        # Without this, http.py of this integration would hide the standard module.
        "-P",
        Path(__file__).with_name("write_archive.py"),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.PIPE,
    )
    if TYPE_CHECKING:
        assert process.stdin is not None
        assert process.stderr is not None
    try:
        # Keep stdin open, the process exits when it's closed.
        process.stdin.write(json.dumps(arguments).encode() + b"\n")
        stderr = await process.stderr.read()
        await process.wait()
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
    if process.returncode:
        raise BackupReaderWriterError(
            f"Error writing the archive (exit code {process.returncode}): "
            f"{stderr.decode(errors='replace').strip()}"
        )


def read_backup(backup_path: Path) -> AgentBackup:
    """Read a backup from disk."""

    with tarfile.open(backup_path, "r:", bufsize=BUF_SIZE) as backup_file:
        if not (data_file := backup_file.extractfile("./backup.json")):
            raise KeyError("backup.json not found in tar file")
        data = json_loads_object(data_file.read())
        addons = [
            AddonInfo(
                name=cast(str, addon["name"]),
                slug=cast(str, addon["slug"]),
                version=cast(str, addon["version"]),
            )
            for addon in cast(list[JsonObjectType], data.get("addons", []))
        ]

        folders = [
            Folder(folder)
            for folder in cast(list[str], data.get("folders", []))
            if folder != "homeassistant"
        ]

        homeassistant_included = False
        homeassistant_version: str | None = None
        database_included = False
        if (
            homeassistant := cast(JsonObjectType, data.get("homeassistant"))
        ) and "version" in homeassistant:
            homeassistant_included = True
            homeassistant_version = cast(str, homeassistant["version"])
            database_included = not cast(
                bool, homeassistant.get("exclude_database", False)
            )

        extra_metadata = cast(dict[str, bool | str], data.get("extra", {}))
        date = extra_metadata.get("supervisor.backup_request_date", data["date"])

        name = cast(str, data["name"])
        # The name is used to derive the on-disk filename via suggested_filename;
        # reject anything that could escape the backup directory.
        safe_name = PureWindowsPath(name).name
        if safe_name != name or name in ("", ".", ".."):
            raise InvalidBackupFilename(f"Invalid backup name: {name!r}")

        return AgentBackup(
            addons=addons,
            backup_id=cast(str, data["slug"]),
            database_included=database_included,
            date=cast(str, date),
            extra_metadata=extra_metadata,
            folders=folders,
            homeassistant_included=homeassistant_included,
            homeassistant_version=homeassistant_version,
            name=name,
            protected=cast(bool, data.get("protected", False)),
            size=backup_path.stat().st_size,
        )


def suggested_filename_from_name_date(name: str, date_str: str) -> str:
    """Suggest a filename for the backup."""
    date = dt_util.parse_datetime(date_str, raise_on_error=True)
    return "_".join(f"{name} {date.strftime('%Y-%m-%d %H.%M %S%f')}.tar".split())


def suggested_filename(backup: AgentBackup) -> str:
    """Suggest a filename for the backup."""
    return suggested_filename_from_name_date(backup.name, backup.date)


def validate_password(path: Path, password: str | None) -> bool:
    """Validate the password.

    This assumes every inner tar is encrypted with the same secure tar version and
    same password.
    """
    with SecureTarArchive(
        path, "r", bufsize=BUF_SIZE, password=password
    ) as backup_file:
        compressed = False
        ha_tar_name = "homeassistant.tar"
        try:
            ha_tar = backup_file.tar.extractfile(ha_tar_name)
        except KeyError:
            compressed = True
            ha_tar_name = "homeassistant.tar.gz"
            try:
                ha_tar = backup_file.tar.extractfile(ha_tar_name)
            except KeyError:
                LOGGER.error("No homeassistant.tar or homeassistant.tar.gz found")
                return False
        try:
            with SecureTarFile(
                path,  # Not used
                gzip=compressed,
                password=password,
                fileobj=ha_tar,
            ):
                # If we can read the tar file, the password is correct
                return True
        except tarfile.ReadError, InvalidPasswordError, SecureTarReadError:
            LOGGER.debug("Invalid password")
            return False
        except Exception:  # noqa: BLE001
            LOGGER.exception("Unexpected error validating password")
    return False


def validate_password_stream(
    input_stream: IO[bytes],
    password: str | None,
) -> None:
    """Validate the password.

    This assumes every inner tar is encrypted with the same secure tar version and
    same password.
    """
    with SecureTarArchive(
        fileobj=input_stream,
        mode="r",
        bufsize=BUF_SIZE,
        streaming=True,
        password=password,
    ) as input_archive:
        for obj in input_archive.tar:
            if not obj.name.endswith((".tar", ".tgz", ".tar.gz")):
                continue
            try:
                with input_archive.extract_tar(obj) as decrypted:
                    if decrypted.plaintext_size is None:
                        raise UnsupportedSecureTarVersion
                    decrypted.read(1)  # Read a single byte to trigger the decryption
            except (InvalidPasswordError, SecureTarReadError) as err:
                raise IncorrectPassword from err
            else:
                return
    raise BackupEmpty


def _copy_tar_info(tar_info: tarfile.TarInfo, size: int) -> tarfile.TarInfo:
    """Copy a tar member header and set a new size.

    Members larger than 8 GiB store their size in a PAX "size" record, which
    tarfile keeps in pax_headers when reading. TarInfo.tobuf gives an existing
    PAX record priority over the size attribute, so drop it to make sure the
    new size is written.
    """
    new_tar_info = copy.deepcopy(tar_info)
    new_tar_info.size = size
    new_tar_info.pax_headers = {
        key: value for key, value in tar_info.pax_headers.items() if key != "size"
    }
    return new_tar_info


def _get_expected_archives(backup: AgentBackup) -> set[str]:
    """Get the expected archives in the backup."""
    # Supervisor specific config, not in the metadata (since Supervisor 2026.03.3)
    expected_archives = {"supervisor"}
    if backup.homeassistant_included:
        expected_archives.add("homeassistant")
    for addon in backup.addons:
        expected_archives.add(addon.slug)
    for folder in backup.folders:
        expected_archives.add(folder.value.replace("/", "_"))
        if folder is Folder.ADDONS:
            # Newer Supervisors name this archive apps_local
            expected_archives.add("apps_local")
    return expected_archives


def decrypt_backup(
    backup: AgentBackup,
    input_stream: IO[bytes],
    output_stream: IO[bytes],
    password: str | None,
    on_done: Callable[[Exception | None], None],
    minimum_size: int,
    key_context: SecureTarRootKeyContext,
) -> None:
    """Decrypt a backup."""
    error: Exception | None = None
    try:
        try:
            with (
                SecureTarArchive(
                    fileobj=input_stream,
                    mode="r",
                    bufsize=BUF_SIZE,
                    streaming=True,
                    password=password,
                ) as input_archive,
                tarfile.open(
                    fileobj=output_stream, mode="w|", bufsize=BUF_SIZE
                ) as output_tar,
            ):
                _decrypt_backup(backup, input_archive, output_tar)
        except (DecryptError, SecureTarError, tarfile.TarError) as err:
            LOGGER.warning("Error decrypting backup: %s", err)
            error = err
        except Abort:
            raise
        except Exception as err:  # noqa: BLE001
            LOGGER.exception("Unexpected error when decrypting backup: %s", err)
            error = err
        else:
            # Pad the output stream to the requested minimum size
            padding = max(minimum_size - output_stream.tell(), 0)
            output_stream.write(b"\0" * padding)
        finally:
            # Write an empty chunk to signal the end of the stream
            output_stream.write(b"")
    except Abort:
        LOGGER.debug("Cipher operation aborted")
    finally:
        on_done(error)


def _decrypt_backup(
    backup: AgentBackup,
    input_archive: SecureTarArchive,
    output_tar: tarfile.TarFile,
) -> None:
    """Decrypt a backup."""
    expected_archives = _get_expected_archives(backup)
    for obj in input_archive.tar:
        # We compare with PurePath to avoid issues with different path separators,
        # for example when backup.json is added as "./backup.json"
        object_path = PurePath(obj.name)
        if object_path == PurePath("backup.json"):
            # Rewrite the backup.json file to indicate that the backup is decrypted
            if not (reader := input_archive.tar.extractfile(obj)):
                raise DecryptError
            metadata = json_loads_object(reader.read())
            metadata["protected"] = False
            updated_metadata_b = json.dumps(metadata).encode()
            metadata_obj = _copy_tar_info(obj, len(updated_metadata_b))
            output_tar.addfile(metadata_obj, BytesIO(updated_metadata_b))
            continue
        prefix, _, suffix = object_path.name.partition(".")
        if suffix not in ("tar", "tgz", "tar.gz"):
            LOGGER.debug("Unknown file %s will not be decrypted", obj.name)
            output_tar.addfile(obj, input_archive.tar.extractfile(obj))
            continue
        if prefix not in expected_archives:
            LOGGER.debug("Unknown inner tar file %s will not be decrypted", obj.name)
            output_tar.addfile(obj, input_archive.tar.extractfile(obj))
            continue
        with input_archive.extract_tar(obj) as decrypted:
            # Guard against SecureTar v1 which doesn't store plaintext size
            if (plaintext_size := decrypted.plaintext_size) is None:
                raise UnsupportedSecureTarVersion
            decrypted_obj = _copy_tar_info(obj, plaintext_size)
            output_tar.addfile(decrypted_obj, decrypted)


def encrypt_backup(
    backup: AgentBackup,
    input_stream: IO[bytes],
    output_stream: IO[bytes],
    password: str | None,
    on_done: Callable[[Exception | None], None],
    minimum_size: int,
    key_context: SecureTarRootKeyContext,
) -> None:
    """Encrypt a backup."""
    error: Exception | None = None
    try:
        try:
            with (
                tarfile.open(
                    fileobj=input_stream, mode="r|", bufsize=BUF_SIZE
                ) as input_tar,
                SecureTarArchive(
                    fileobj=output_stream,
                    mode="w",
                    bufsize=BUF_SIZE,
                    streaming=True,
                    root_key_context=key_context,
                    create_version=SECURETAR_CREATE_VERSION,
                ) as output_archive,
            ):
                _encrypt_backup(backup, input_tar, output_archive)
        except (EncryptError, SecureTarError, tarfile.TarError) as err:
            LOGGER.warning("Error encrypting backup: %s", err)
            error = err
        except Abort:
            raise
        except Exception as err:  # noqa: BLE001
            LOGGER.exception("Unexpected error when encrypting backup: %s", err)
            error = err
        else:
            # Pad the output stream to the requested minimum size
            padding = max(minimum_size - output_stream.tell(), 0)
            output_stream.write(b"\0" * padding)
        finally:
            # Write an empty chunk to signal the end of the stream
            output_stream.write(b"")
    except Abort:
        LOGGER.debug("Cipher operation aborted")
    finally:
        on_done(error)


def _encrypt_backup(
    backup: AgentBackup,
    input_tar: tarfile.TarFile,
    output_archive: SecureTarArchive,
) -> None:
    """Encrypt a backup."""
    inner_tar_idx = 0
    expected_archives = _get_expected_archives(backup)
    for obj in input_tar:
        # We compare with PurePath to avoid issues with different path separators,
        # for example when backup.json is added as "./backup.json"
        object_path = PurePath(obj.name)
        if object_path == PurePath("backup.json"):
            # Rewrite the backup.json file to indicate that the backup is encrypted
            if not (reader := input_tar.extractfile(obj)):
                raise EncryptError
            metadata = json_loads_object(reader.read())
            metadata["protected"] = True
            updated_metadata_b = json.dumps(metadata).encode()
            metadata_obj = _copy_tar_info(obj, len(updated_metadata_b))
            output_archive.tar.addfile(metadata_obj, BytesIO(updated_metadata_b))
            continue
        prefix, _, suffix = object_path.name.partition(".")
        if suffix not in ("tar", "tgz", "tar.gz"):
            LOGGER.debug("Unknown file %s will not be encrypted", obj.name)
            output_archive.tar.addfile(obj, input_tar.extractfile(obj))
            continue
        if prefix not in expected_archives:
            LOGGER.debug("Unknown inner tar file %s will not be encrypted", obj.name)
            continue
        if (fileobj := input_tar.extractfile(obj)) is None:
            LOGGER.debug(
                "Non regular inner tar file %s will not be encrypted", obj.name
            )
            continue
        output_archive.import_tar(fileobj, obj, derived_key_id=inner_tar_idx)
        inner_tar_idx += 1


@dataclass(kw_only=True)
class _CipherWorkerStatus:
    done: asyncio.Event
    error: Exception | None = None
    reader: AsyncIteratorReader
    thread: threading.Thread
    writer: AsyncIteratorWriter


class _CipherBackupStreamer:
    """Encrypt or decrypt a backup."""

    _cipher_func: Callable[
        [
            AgentBackup,
            IO[bytes],
            IO[bytes],
            str | None,
            Callable[[Exception | None], None],
            int,
            SecureTarRootKeyContext,
        ],
        None,
    ]

    def __init__(
        self,
        hass: HomeAssistant,
        backup: AgentBackup,
        open_stream: Callable[[], Coroutine[Any, Any, AsyncIterator[bytes]]],
        password: str,
    ) -> None:
        """Initialize."""
        self._workers: list[_CipherWorkerStatus] = []
        self._backup = backup
        self._hass = hass
        self._open_stream = open_stream
        self._password = password
        self._key_context = SecureTarRootKeyContext(password)

    def size(self) -> int:
        """Return the maximum size of the decrypted or encrypted backup."""
        return get_archive_max_ciphertext_size(
            self._backup.size, SECURETAR_CREATE_VERSION, self._num_tar_files()
        )

    def _num_tar_files(self) -> int:
        """Return the number of inner tar files."""
        b = self._backup
        return len(b.addons) + len(b.folders) + b.homeassistant_included + 1

    async def open_stream(self) -> AsyncIterator[bytes]:
        """Open a stream."""

        def on_done(error: Exception | None) -> None:
            """Call by the worker thread when it's done."""
            worker_status.error = error
            self._hass.loop.call_soon_threadsafe(worker_status.done.set)

        stream = await self._open_stream()
        reader = AsyncIteratorReader(self._hass.loop, stream)
        writer = AsyncIteratorWriter(self._hass.loop)
        worker = threading.Thread(
            target=self._cipher_func,
            args=[
                self._backup,
                reader,
                writer,
                self._password,
                on_done,
                self.size(),
                self._key_context,
            ],
        )
        worker_status = _CipherWorkerStatus(
            done=asyncio.Event(), reader=reader, thread=worker, writer=writer
        )
        self._workers.append(worker_status)
        worker.start()
        return writer

    async def wait(self) -> None:
        """Stop the worker threads, wait for them to finish and close the streams.

        This must be called also when the stream is not fully consumed, or a
        worker thread may be blocked forever.
        """
        for worker in self._workers:
            worker.reader.abort()
            worker.writer.abort()
        await asyncio.gather(*(worker.done.wait() for worker in self._workers))
        await asyncio.gather(*(worker.reader.aclose() for worker in self._workers))
        await self._hass.async_add_executor_job(self._join_workers)

    def _join_workers(self) -> None:
        """Wait for the worker threads to finish."""
        for worker in self._workers:
            if worker.thread.is_alive():
                worker.thread.join()


class DecryptedBackupStreamer(_CipherBackupStreamer):
    """Decrypt a backup."""

    _cipher_func = staticmethod(decrypt_backup)

    def backup(self) -> AgentBackup:
        """Return the decrypted backup."""
        return replace(self._backup, protected=False, size=self.size())


class EncryptedBackupStreamer(_CipherBackupStreamer):
    """Encrypt a backup."""

    _cipher_func = staticmethod(encrypt_backup)

    def backup(self) -> AgentBackup:
        """Return the encrypted backup."""
        return replace(self._backup, protected=True, size=self.size())


async def iter_upload_chunks(contents: aiohttp.BodyPartReader) -> AsyncIterator[bytes]:
    """Yield chunks of an uploaded file.

    Iterating a BodyPartReader reads the whole part into memory and enforces the
    request's client_max_size limit; reading it in chunks does neither.
    """
    while chunk := await contents.read_chunk(BUF_SIZE):
        yield chunk


async def receive_file(
    hass: HomeAssistant, stream: AsyncIterator[bytes], path: Path
) -> None:
    """Receive a file from a stream and write it to a file."""
    queue: SimpleQueue[tuple[bytes, asyncio.Future[None] | None] | None] = SimpleQueue()

    def _sync_queue_consumer() -> None:
        with path.open("wb") as file_handle:
            while True:
                if (_chunk_future := queue.get()) is None:
                    break
                _chunk, _future = _chunk_future
                if _future is not None:
                    hass.loop.call_soon_threadsafe(_future.set_result, None)
                file_handle.write(_chunk)

    fut: asyncio.Future[None] | None = None
    try:
        fut = hass.async_add_executor_job(_sync_queue_consumer)
        chunks_sent = 0
        async for chunk in stream:
            chunks_sent += 1
            if chunks_sent % 5 != 0:
                queue.put_nowait((chunk, None))
                continue

            chunk_future = hass.loop.create_future()
            queue.put_nowait((chunk, chunk_future))
            await asyncio.wait(
                (fut, chunk_future),
                return_when=asyncio.FIRST_COMPLETED,
            )
            if fut.done():
                # The executor job failed
                break
    finally:
        # Always terminate the queue consumer, also if the stream raised or the
        # task was cancelled.
        queue.put_nowait(None)
        if fut is not None:
            await fut
