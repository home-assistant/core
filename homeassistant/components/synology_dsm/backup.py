"""Support for Synology DSM backup agents."""

from collections.abc import AsyncIterator, Callable, Coroutine
import logging
from time import monotonic
from typing import TYPE_CHECKING, Any, override

from aiohttp import StreamReader
from synology_dsm.api.file_station import SynoFileStation
from synology_dsm.exceptions import SynologyDSMAPIErrorException

from homeassistant.components.backup import (
    AgentBackup,
    BackupAgent,
    BackupAgentError,
    BackupNotFound,
    OnProgressCallback,
    suggested_filename,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import ChunkAsyncStreamIterator
from homeassistant.helpers.json import json_dumps
from homeassistant.util.async_ import gather_with_limited_concurrency
from homeassistant.util.json import JsonObjectType, json_loads_object

from .const import (
    CONF_BACKUP_PATH,
    CONF_BACKUP_SHARE,
    DATA_BACKUP_AGENT_LISTENERS,
    DOMAIN,
)
from .coordinator import SynologyDSMConfigEntry

LOGGER = logging.getLogger(__name__)

CACHE_TTL = 300
METADATA_DOWNLOAD_CONCURRENCY = 4


def suggested_filenames(backup: AgentBackup) -> tuple[str, str]:
    """Suggest filenames for the backup.

    returns a tuple of tar_filename and meta_filename
    """
    base_name = suggested_filename(backup).rsplit(".", 1)[0]
    return (f"{base_name}.tar", f"{base_name}_meta.json")


async def async_get_backup_agents(
    hass: HomeAssistant,
) -> list[BackupAgent]:
    """Return a list of backup agents."""
    entries: list[SynologyDSMConfigEntry] = hass.config_entries.async_loaded_entries(
        DOMAIN
    )
    if not entries:
        LOGGER.debug("No proper config entry found")
        return []
    return [
        SynologyDSMBackupAgent(hass, entry, entry.unique_id)
        for entry in entries
        if entry.unique_id is not None
        and entry.runtime_data.api.file_station
        and entry.options.get(CONF_BACKUP_PATH)
        and entry.runtime_data.coordinator_central.last_update_success
    ]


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


class SynologyDSMBackupAgent(BackupAgent):
    """Synology DSM backup agent."""

    domain = DOMAIN

    def __init__(
        self, hass: HomeAssistant, entry: SynologyDSMConfigEntry, unique_id: str
    ) -> None:
        """Initialize the Synology DSM backup agent."""
        super().__init__()
        LOGGER.debug("Initializing Synology DSM backup agent for %s", entry.unique_id)
        self.name = entry.title
        self.unique_id = unique_id
        self.path = (
            f"{entry.options[CONF_BACKUP_SHARE]}/{entry.options[CONF_BACKUP_PATH]}"
        )
        syno_data = entry.runtime_data
        self.api = syno_data.api
        self.backup_base_names: dict[str, str] = {}
        self._cache_backups: dict[str, AgentBackup] = {}
        self._cache_base_names: dict[str, str] = {}
        self._cache_expiration = 0.0
        self._cache_version = 0

    def _invalidate_cache(self) -> None:
        """Make the next listing read the backup folder again."""
        self._cache_expiration = 0.0
        self._cache_version += 1

    @property
    def _file_station(self) -> SynoFileStation:
        if TYPE_CHECKING:
            # we ensure that file_station exist already in async_get_backup_agents
            assert self.api.file_station
        return self.api.file_station

    async def _async_backup_filenames(
        self,
        backup_id: str,
    ) -> tuple[str, str]:
        """Return the actual backup filenames.

        :param backup_id: The ID of the backup that was returned in async_list_backups.
        :return: A tuple of tar_filename and meta_filename
        """
        await self.async_get_backup(backup_id)
        base_name = self.backup_base_names[backup_id]
        return (f"{base_name}.tar", f"{base_name}_meta.json")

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
        (filename_tar, _) = await self._async_backup_filenames(backup_id)

        try:
            resp = await self._file_station.download_file(
                path=self.path,
                filename=filename_tar,
            )
        except SynologyDSMAPIErrorException as err:
            raise BackupAgentError("Failed to download backup") from err

        if TYPE_CHECKING:
            assert isinstance(resp, StreamReader)

        return ChunkAsyncStreamIterator(resp)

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
        """

        (filename_tar, filename_meta) = suggested_filenames(backup)
        stream = await open_stream()

        async def stream_with_progress() -> AsyncIterator[bytes]:
            bytes_uploaded = 0
            async for chunk in stream:
                bytes_uploaded += len(chunk)
                on_progress(bytes_uploaded=bytes_uploaded)
                yield chunk

        # upload backup.tar file first
        try:
            await self._file_station.upload_file(
                path=self.path,
                filename=filename_tar,
                source=stream_with_progress(),
                create_parents=True,
            )
        except SynologyDSMAPIErrorException as err:
            raise BackupAgentError("Failed to upload backup") from err

        # upload backup_meta.json file when backup.tar was successful uploaded
        try:
            await self._file_station.upload_file(
                path=self.path,
                filename=filename_meta,
                source=json_dumps(backup.as_dict()).encode(),
            )
        except SynologyDSMAPIErrorException as err:
            raise BackupAgentError("Failed to upload backup") from err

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
        (filename_tar, filename_meta) = await self._async_backup_filenames(backup_id)

        for filename in (filename_tar, filename_meta):
            try:
                await self._file_station.delete_file(path=self.path, filename=filename)
            except SynologyDSMAPIErrorException as err:
                err_args: dict = err.args[0]
                if int(err_args.get("code", 0)) != 900 or (
                    (err_details := err_args.get("details")) is not None
                    and isinstance(err_details, list)
                    and isinstance(err_details[0], dict)
                    and int(err_details[0].get("code", 0))
                    != 408  # No such file or directory
                ):
                    LOGGER.error("Failed to delete backup: %s", err)
                    raise BackupAgentError("Failed to delete backup") from err

        self._invalidate_cache()

    @override
    async def async_list_backups(self, **kwargs: Any) -> list[AgentBackup]:
        """List backups."""
        return list((await self._async_list_backups(**kwargs)).values())

    async def _async_list_backups(self, **kwargs: Any) -> dict[str, AgentBackup]:
        """List backups."""
        if monotonic() < self._cache_expiration:
            # _async_backup_filenames reads the base names of the returned listing
            self.backup_base_names = self._cache_base_names
            return self._cache_backups
        cache_version = self._cache_version

        async def _download_meta_data(filename: str) -> JsonObjectType:
            try:
                resp = await self._file_station.download_file(
                    path=self.path, filename=filename
                )
            except SynologyDSMAPIErrorException as err:
                raise BackupAgentError("Failed to download meta data") from err

            if TYPE_CHECKING:
                assert isinstance(resp, StreamReader)

            try:
                return json_loads_object(await resp.read())
            # pylint: disable-next=home-assistant-broad-exception-caught
            except Exception as err:
                raise BackupAgentError("Failed to read meta data") from err

        async def _try_download_meta_data(filename: str) -> JsonObjectType | None:
            try:
                return await _download_meta_data(filename)
            except BackupAgentError as err:
                LOGGER.error("Failed to download meta data: %s", err)
                return None

        try:
            files = await self._file_station.get_files(path=self.path, limit=1000)
        except SynologyDSMAPIErrorException as err:
            raise BackupAgentError("Failed to list backups") from err

        if TYPE_CHECKING:
            assert files

        meta_filenames = [
            file.name for file in files if file.name.endswith("_meta.json")
        ]
        meta_datas: list[JsonObjectType | None] = await gather_with_limited_concurrency(
            METADATA_DOWNLOAD_CONCURRENCY,
            *(_try_download_meta_data(filename) for filename in meta_filenames),
        )

        backups: dict[str, AgentBackup] = {}
        backup_base_names: dict[str, str] = {}
        for filename, meta_data in zip(meta_filenames, meta_datas, strict=True):
            if meta_data is None:
                continue
            agent_backup = AgentBackup.from_dict(meta_data)
            backup_id = agent_backup.backup_id
            backups[backup_id] = agent_backup
            backup_base_names[backup_id] = filename.replace("_meta.json", "")
        self.backup_base_names = backup_base_names
        # Don't cache an incomplete listing or one older than the last upload or delete
        if None not in meta_datas and cache_version == self._cache_version:
            self._cache_backups = backups
            self._cache_base_names = backup_base_names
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
