"""Backup platform for the iCloud integration."""

import asyncio
from collections.abc import AsyncIterator, Callable, Coroutine, Iterator
from dataclasses import dataclass
import functools
import io
import logging
import secrets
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
from .const import DATA_BACKUP_AGENT_LISTENERS, DOMAIN
from .coordinator import _is_pcs_access_error

_LOGGER = logging.getLogger(__name__)

BACKUP_FOLDER = "Home Assistant backups"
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
    """Return a new file name for a backup, without the suffix.

    iCloud Drive does not accept a slash in a name and shows a colon as a slash.
    The token keeps the files of every upload apart, so an upload never has to
    replace a file.
    """
    name = suggested_filename(backup).removesuffix(ARCHIVE_SUFFIX)
    name = name.replace("/", "_").replace(":", "_")
    return f"{name}_{secrets.token_hex(4)}"


def _delete_files(folder: DriveNode, names: tuple[str, ...]) -> None:
    """Delete the files with the given names from a folder."""
    for node in folder.get_children(force=True):
        if node.type == "file" and node.name in names:
            node.delete()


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
        self._entry = entry
        self._account = entry.runtime_data
        self.name = entry.title
        self.unique_id = entry.entry_id
        # Listing, deleting and the steps around an upload run one at a time
        self._lock = asyncio.Lock()
        self._cache: dict[str, _StoredBackup] = {}
        self._cache_expiration = 0.0
        self._pcs_unavailable = False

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
            if _is_pcs_access_error(err):
                # Asking again would prompt the Apple devices of the user again
                self._pcs_unavailable = True
            translation_key = "agent_operation_failed"
            if _is_auth_failure(err):
                translation_key = "agent_authentication_failed"
                self._entry.async_start_reauth(self._hass)
            raise BackupAgentError(
                translation_domain=BACKUP_DOMAIN, translation_key=translation_key
            ) from err

    def _root(self) -> DriveNode:
        """Return the root folder of iCloud Drive."""
        if (api := self._account.api) is None:
            raise BackupAgentError(
                translation_domain=BACKUP_DOMAIN,
                translation_key="agent_authentication_failed",
            )
        if self._pcs_unavailable:
            raise BackupAgentError(
                translation_domain=BACKUP_DOMAIN,
                translation_key="agent_operation_failed",
            )
        return api.drive.root

    def _find_folder(self, root: DriveNode) -> DriveNode | None:
        """Return the backup folder, which only exists after the first upload."""
        for node in root.get_children(force=True):
            if node.type == "folder" and node.name == BACKUP_FOLDER:
                return node
        return None

    def _create_folder(self) -> DriveNode:
        """Return the backup folder, after creating it if needed."""
        root = self._root()
        if (folder := self._find_folder(root)) is None:
            root.mkdir(BACKUP_FOLDER)
            folder = self._find_folder(root)
        if folder is None:
            raise ValueError("The backup folder could not be created")
        return folder

    def _stored_backups(self) -> dict[str, _StoredBackup]:
        """Read the metadata of every complete backup in the folder."""
        if (folder := self._find_folder(self._root())) is None:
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
            with node.open(timeout=REQUEST_TIMEOUT) as response:
                response.raise_for_status()
                content = response.content
            try:
                backup = AgentBackup.from_dict(json_loads_object(content))
            except KeyError, TypeError, ValueError:
                _LOGGER.warning("Ignoring invalid backup metadata in %s", name)
                continue
            stored[backup.backup_id] = _StoredBackup(backup, archive, node)
        return stored

    async def _async_stored_backups(self) -> dict[str, _StoredBackup]:
        """Return the backups, from the cache while it is fresh.

        The caller holds the lock.
        """
        if monotonic() >= self._cache_expiration:
            self._cache = await self._async_call(
                OPERATION_TIMEOUT, self._stored_backups
            )
            self._cache_expiration = monotonic() + CACHE_TTL
        return self._cache

    async def _async_stored_backup(self, backup_id: str) -> _StoredBackup:
        """Return a backup. The caller holds the lock."""
        stored = await self._async_stored_backups()
        if backup_id not in stored:
            raise BackupNotFound(f"Backup {backup_id} not found")
        return stored[backup_id]

    @staticmethod
    def _open(archive: DriveNode) -> Response:
        """Start the download of an archive."""
        response = archive.open(stream=True, timeout=REQUEST_TIMEOUT)
        try:
            response.raise_for_status()
        except RequestException:
            response.close()
            raise
        return response

    @staticmethod
    def _upload(
        folder: DriveNode,
        base_name: str,
        backup: AgentBackup,
        reader: AsyncIteratorReader,
        on_progress: Callable[[int], None],
    ) -> None:
        """Upload the archive and then the metadata that makes it a backup."""
        names = (base_name + ARCHIVE_SUFFIX, base_name + METADATA_SUFFIX)
        metadata = json_bytes(backup.as_dict())
        try:
            folder.upload_stream(
                reader,
                names[0],
                backup.size,
                on_progress=on_progress,
                timeout=REQUEST_TIMEOUT,
            )
            folder.upload_stream(
                io.BytesIO(metadata), names[1], len(metadata), timeout=REQUEST_TIMEOUT
            )
        except Exception:
            # An archive without metadata is not listed and would never be deleted
            try:
                _delete_files(folder, names)
            except PyiCloudException, RequestException, KeyError, ValueError:
                _LOGGER.warning("Could not remove the incomplete upload %s", names[0])
            raise

    @staticmethod
    def _delete(stored: _StoredBackup) -> None:
        """Delete both files of a backup, the archive first.

        A delete that is interrupted then leaves the small metadata file behind
        instead of an archive that is not listed and would never be deleted.
        """
        stored.archive.delete()
        stored.metadata.delete()

    async def _async_delete(self, stored: _StoredBackup) -> None:
        """Delete a backup. The caller holds the lock."""
        try:
            await self._async_call(OPERATION_TIMEOUT, self._delete, stored)
        except BackupAgentError:
            self._cache_expiration = 0.0
            raise
        if self._cache.get(stored.backup.backup_id) is stored:
            del self._cache[stored.backup.backup_id]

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
        async with self._lock:
            stored = await self._async_stored_backup(backup_id)
        response = await self._async_call(OPERATION_TIMEOUT, self._open, stored.archive)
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

        async with self._lock:
            # Kept until the new upload is complete
            previous = (await self._async_stored_backups()).get(backup.backup_id)
            folder = await self._async_call(OPERATION_TIMEOUT, self._create_folder)

        reader = AsyncIteratorReader(self._hass.loop, await open_stream())
        try:
            # Every request of the upload has a timeout of its own
            await self._async_call(
                None,
                self._upload,
                folder,
                _base_name(backup),
                backup,
                reader,
                report_progress,
            )
        finally:
            # Also stops the upload in the executor if this task is cancelled
            await reader.aclose()
            self._cache_expiration = 0.0

        if previous is not None:
            async with self._lock:
                await self._async_delete(previous)
                self._cache_expiration = 0.0

    @override
    async def async_delete_backup(
        self,
        backup_id: str,
        **kwargs: Any,
    ) -> None:
        """Delete a backup file.

        :param backup_id: The ID of the backup that was returned in async_list_backups.
        """
        async with self._lock:
            await self._async_delete(await self._async_stored_backup(backup_id))

    @override
    async def async_list_backups(self, **kwargs: Any) -> list[AgentBackup]:
        """List backups."""
        async with self._lock:
            stored = await self._async_stored_backups()
            return [item.backup for item in stored.values()]

    @override
    async def async_get_backup(
        self,
        backup_id: str,
        **kwargs: Any,
    ) -> AgentBackup:
        """Return a backup."""
        async with self._lock:
            return (await self._async_stored_backup(backup_id)).backup
