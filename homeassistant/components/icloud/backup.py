"""Backup platform for the iCloud integration."""

import asyncio
from collections.abc import AsyncIterator, Callable, Coroutine, Iterator
from dataclasses import dataclass
import functools
import io
import logging
import threading
from time import monotonic
from typing import Any, override

from pyicloud.exceptions import PyiCloudException
from pyicloud.services.drive import DriveNode
from requests import Response
from requests.exceptions import RequestException

from homeassistant.components.backup import (
    DOMAIN as BACKUP_DOMAIN,
    AgentBackup,
    BackupAgent,
    BackupAgentError,
    BackupNotFound,
    OnProgressCallback,
    suggested_filename,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.json import json_bytes
from homeassistant.util.async_iterator import AsyncIteratorReader, ResourceChunkIterator
from homeassistant.util.json import json_loads_object

from .account import IcloudConfigEntry, _is_auth_failure
from .const import BACKUP_FOLDER, DATA_BACKUP_AGENT_LISTENERS, DOMAIN

_LOGGER = logging.getLogger(__name__)

CACHE_TTL = 300
DOWNLOAD_CHUNK_SIZE = 1024 * 1024
# Connect and read timeout of every request. The connect timeout also limits
# each write of an upload.
REQUEST_TIMEOUT = (30.0, 300.0)
# Limit for the operations that pyicloud has no timeout for. iCloud can take
# more than a minute to list a folder after a file in it was added or deleted.
OPERATION_TIMEOUT = 600

ARCHIVE_SUFFIX = ".tar"
METADATA_SUFFIX = ".metadata.json"


@dataclass(frozen=True, slots=True)
class _StoredBackup:
    """A backup in iCloud Drive and the nodes of its two files."""

    backup: AgentBackup
    archive: DriveNode
    metadata: DriveNode


def _base_name(backup: AgentBackup) -> str:
    """Return the file name of a backup without its suffix.

    iCloud Drive does not accept a slash in a name and shows a colon as a slash.
    """
    name = suggested_filename(backup).removesuffix(ARCHIVE_SUFFIX)
    return name.replace("/", "_").replace(":", "_")


def _read_chunk(lock: threading.Lock, chunks: Iterator[bytes]) -> bytes:
    """Read the next chunk of a download."""
    with lock:
        return next(chunks, b"")


def _close_response(lock: threading.Lock, response: Response) -> None:
    """Close a download response once no read is running."""
    with lock:
        response.close()


async def async_get_backup_agents(
    hass: HomeAssistant,
    **kwargs: Any,
) -> list[BackupAgent]:
    """Return a backup agent for every loaded iCloud account."""
    entries: list[IcloudConfigEntry] = hass.config_entries.async_loaded_entries(DOMAIN)
    return [IcloudBackupAgent(hass, entry) for entry in entries]


@callback
def async_register_backup_agents_listener(
    hass: HomeAssistant,
    *,
    listener: Callable[[], None],
    **kwargs: Any,
) -> Callable[[], None]:
    """Register a listener to be called when agents are added or removed.

    :return: A function to unregister the listener.
    """
    hass.data.setdefault(DATA_BACKUP_AGENT_LISTENERS, []).append(listener)

    @callback
    def remove_listener() -> None:
        """Remove the listener."""
        hass.data[DATA_BACKUP_AGENT_LISTENERS].remove(listener)
        if not hass.data[DATA_BACKUP_AGENT_LISTENERS]:
            del hass.data[DATA_BACKUP_AGENT_LISTENERS]

    return remove_listener


class IcloudBackupAgent(BackupAgent):
    """Backup agent storing backups in a folder in iCloud Drive.

    Every backup is an archive and a metadata file with the same base name. The
    metadata file is written last, so an archive without one is an upload that
    did not finish and is not listed.
    """

    domain = DOMAIN

    def __init__(self, hass: HomeAssistant, entry: IcloudConfigEntry) -> None:
        """Initialize the iCloud backup agent."""
        super().__init__()
        self._hass = hass
        self._account = entry.runtime_data
        self.name = entry.title
        self.unique_id = entry.entry_id
        self._cache: dict[str, AgentBackup] = {}
        self._cache_expiration = 0.0
        self._cache_version = 0

    def _invalidate_cache(self) -> None:
        """Make the next listing read the backup folder again."""
        self._cache_expiration = 0.0
        self._cache_version += 1

    async def _async_call[*_Ts, _R](
        self, timeout: float | None, func: Callable[[*_Ts], _R], *args: *_Ts
    ) -> _R:
        """Run a blocking iCloud Drive operation and translate its errors.

        pyicloud has no timeout for listing a folder or deleting a file. The
        timeout here stops waiting for the operation, but cannot stop it.
        """
        try:
            async with asyncio.timeout(timeout):
                return await self._hass.async_add_executor_job(func, *args)
        except BackupAgentError:
            raise
        except TimeoutError as err:
            raise BackupAgentError(
                translation_domain=BACKUP_DOMAIN,
                translation_key="agent_operation_timed_out",
            ) from err
        except (PyiCloudException, RequestException, KeyError, ValueError) as err:
            _LOGGER.debug("iCloud Drive operation failed", exc_info=True)
            raise BackupAgentError(
                translation_domain=BACKUP_DOMAIN,
                translation_key=(
                    "agent_authentication_failed"
                    if _is_auth_failure(err)
                    else "agent_operation_failed"
                ),
            ) from err

    def _folder(self, *, create: bool = False) -> DriveNode | None:
        """Return the backup folder, which only exists after the first upload."""
        if (api := self._account.api) is None:
            raise BackupAgentError(
                translation_domain=BACKUP_DOMAIN,
                translation_key="agent_authentication_failed",
            )
        root = api.drive.root
        for attempt in range(2):
            for node in root.get_children(force=True):
                if node.type == "folder" and node.name == BACKUP_FOLDER:
                    return node
            if not create or attempt:
                break
            root.mkdir(BACKUP_FOLDER)
        if create:
            raise ValueError("The backup folder could not be created")
        return None

    def _stored_backups(self, folder: DriveNode | None) -> dict[str, _StoredBackup]:
        """Read the metadata of every complete backup in the folder."""
        if folder is None:
            return {}
        nodes = {
            node.name: node
            for node in folder.get_children(force=True)
            if node.type == "file"
        }
        stored: dict[str, _StoredBackup] = {}
        for name, node in nodes.items():
            if not name.endswith(METADATA_SUFFIX):
                continue
            archive = nodes.get(name.removesuffix(METADATA_SUFFIX) + ARCHIVE_SUFFIX)
            if archive is None:
                continue
            try:
                with node.open(timeout=REQUEST_TIMEOUT) as response:
                    response.raise_for_status()
                    backup = AgentBackup.from_dict(json_loads_object(response.content))
            except KeyError, TypeError, ValueError:
                _LOGGER.warning("Ignoring invalid backup metadata in %s", name)
                continue
            stored[backup.backup_id] = _StoredBackup(backup, archive, node)
        return stored

    def _stored_backup(self, backup_id: str) -> _StoredBackup:
        """Return a backup from a fresh listing of the folder."""
        stored = self._stored_backups(self._folder())
        if backup_id not in stored:
            raise BackupNotFound(f"Backup {backup_id} not found")
        return stored[backup_id]

    def _open(self, backup_id: str) -> Response:
        """Start the download of an archive."""
        archive = self._stored_backup(backup_id).archive
        response = archive.open(stream=True, timeout=REQUEST_TIMEOUT)
        try:
            response.raise_for_status()
        except RequestException:
            response.close()
            raise
        return response

    def _prepare_upload(self, backup: AgentBackup) -> DriveNode:
        """Return the folder to upload to, without the files of this backup.

        iCloud Drive would keep both files of an upload that is repeated.
        """
        folder = self._folder(create=True)
        assert folder is not None
        base_name = _base_name(backup)
        for name in (base_name + METADATA_SUFFIX, base_name + ARCHIVE_SUFFIX):
            for node in folder.get_children(force=True):
                if node.type == "file" and node.name == name:
                    node.delete()
        return folder

    def _upload(
        self,
        folder: DriveNode,
        backup: AgentBackup,
        reader: AsyncIteratorReader,
        on_progress: Callable[[int], None],
    ) -> None:
        """Upload the archive and then the metadata that makes it a backup."""
        base_name = _base_name(backup)
        folder.upload_stream(
            reader,
            base_name + ARCHIVE_SUFFIX,
            backup.size,
            on_progress=on_progress,
            timeout=REQUEST_TIMEOUT,
        )
        metadata = json_bytes(backup.as_dict())
        folder.upload_stream(
            io.BytesIO(metadata),
            base_name + METADATA_SUFFIX,
            len(metadata),
            timeout=REQUEST_TIMEOUT,
        )

    def _delete(self, backup_id: str) -> None:
        """Delete both files of a backup, the metadata first.

        A delete that is interrupted then leaves an archive that is not listed,
        instead of a backup that cannot be restored.
        """
        stored = self._stored_backup(backup_id)
        stored.metadata.delete()
        stored.archive.delete()

    def _list(self) -> dict[str, AgentBackup]:
        """List the backups in the folder."""
        return {
            backup_id: stored.backup
            for backup_id, stored in self._stored_backups(self._folder()).items()
        }

    @override
    async def async_download_backup(
        self,
        backup_id: str,
        **kwargs: Any,
    ) -> AsyncIterator[bytes]:
        """Download a backup file.

        :param backup_id: The ID of the backup that was returned in async_list_backups.
        :return: An async iterator that yields bytes.
        """
        response = await self._async_call(OPERATION_TIMEOUT, self._open, backup_id)
        chunks = response.iter_content(DOWNLOAD_CHUNK_SIZE)
        lock = threading.Lock()
        close = functools.partial(
            self._hass.async_add_executor_job, _close_response, lock, response
        )
        return ResourceChunkIterator(
            functools.partial(
                self._hass.async_add_executor_job, _read_chunk, lock, chunks
            ),
            close=close,
            aclose=close,
        )

    @override
    async def async_upload_backup(
        self,
        *,
        open_stream: Callable[[], Coroutine[Any, Any, AsyncIterator[bytes]]],
        backup: AgentBackup,
        on_progress: OnProgressCallback,
        **kwargs: Any,
    ) -> None:
        """Upload a backup.

        :param open_stream: A function returning an async iterator that yields bytes.
        :param backup: Metadata about the backup that should be uploaded.
        :param on_progress: A callback to report the number of uploaded bytes.
        """

        def report_progress(bytes_uploaded: int) -> None:
            """Report the progress from the executor."""
            self._hass.loop.call_soon_threadsafe(
                functools.partial(on_progress, bytes_uploaded=bytes_uploaded)
            )

        reader = AsyncIteratorReader(self._hass.loop, await open_stream())
        try:
            folder = await self._async_call(
                OPERATION_TIMEOUT, self._prepare_upload, backup
            )
            # Every request of the upload has a timeout of its own
            await self._async_call(
                None, self._upload, folder, backup, reader, report_progress
            )
        finally:
            # Also stops the upload in the executor if this task is cancelled
            await reader.aclose()
            self._invalidate_cache()

    @override
    async def async_delete_backup(
        self,
        backup_id: str,
        **kwargs: Any,
    ) -> None:
        """Delete a backup file.

        :param backup_id: The ID of the backup that was returned in async_list_backups.
        """
        try:
            await self._async_call(OPERATION_TIMEOUT, self._delete, backup_id)
        finally:
            self._invalidate_cache()

    @override
    async def async_list_backups(self, **kwargs: Any) -> list[AgentBackup]:
        """List backups."""
        return list((await self._async_list_backups()).values())

    async def _async_list_backups(self) -> dict[str, AgentBackup]:
        """List backups, from the cache while it is fresh."""
        if monotonic() < self._cache_expiration:
            return self._cache
        cache_version = self._cache_version
        backups = await self._async_call(OPERATION_TIMEOUT, self._list)
        # Don't cache a listing older than the last upload or delete
        if cache_version == self._cache_version:
            self._cache = backups
            self._cache_expiration = monotonic() + CACHE_TTL
        return backups

    @override
    async def async_get_backup(
        self,
        backup_id: str,
        **kwargs: Any,
    ) -> AgentBackup:
        """Return a backup."""
        backups = await self._async_list_backups()
        if backup_id not in backups:
            raise BackupNotFound(f"Backup {backup_id} not found")
        return backups[backup_id]
