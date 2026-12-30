"""Backup platform for the SFTP Storage integration."""

from collections.abc import AsyncGenerator, AsyncIterator, Callable, Coroutine
from contextlib import asynccontextmanager
from typing import Any, override

from asyncssh.misc import Error as SSHError
from asyncssh.sftp import SFTPError

from homeassistant.components.backup import (
    DOMAIN as BACKUP_DOMAIN,
    AgentBackup,
    BackupAgent,
    BackupAgentError,
    BackupNotFound,
    OnProgressCallback,
)
from homeassistant.core import HomeAssistant, callback

from . import SFTPConfigEntry
from .client import BackupAgentClient, SFTPAuthenticationError
from .const import DATA_BACKUP_AGENT_LISTENERS, DOMAIN, LOGGER


async def async_get_backup_agents(
    hass: HomeAssistant,
) -> list[BackupAgent]:
    """Register the backup agents."""
    entries: list[SFTPConfigEntry] = hass.config_entries.async_loaded_entries(DOMAIN)
    return [SFTPBackupAgent(hass, entry) for entry in entries]


@callback
def async_register_backup_agents_listener(
    hass: HomeAssistant,
    *,
    listener: Callable[[], None],
    **kwargs: Any,
) -> Callable[[], None]:
    """Register a listener to be called when agents are added or removed."""
    hass.data.setdefault(DATA_BACKUP_AGENT_LISTENERS, []).append(listener)

    @callback
    def remove_listener() -> None:
        """Remove the listener."""
        hass.data[DATA_BACKUP_AGENT_LISTENERS].remove(listener)
        if not hass.data[DATA_BACKUP_AGENT_LISTENERS]:
            del hass.data[DATA_BACKUP_AGENT_LISTENERS]

    return remove_listener


class SFTPBackupAgent(BackupAgent):
    """SFTP Backup Storage agent."""

    domain = DOMAIN

    def __init__(self, hass: HomeAssistant, entry: SFTPConfigEntry) -> None:
        """Initialize the SFTPBackupAgent backup sync agent."""
        super().__init__()
        self._entry: SFTPConfigEntry = entry
        self._hass: HomeAssistant = hass
        self.name: str = entry.title
        self.unique_id: str = entry.entry_id

    @asynccontextmanager
    async def _open_client(self) -> AsyncGenerator[BackupAgentClient]:
        """Connect to the server, and ask for a new login if it's not accepted."""
        try:
            async with BackupAgentClient(self._entry, self._hass) as client:
                yield client
        except SFTPAuthenticationError:
            self._entry.async_start_reauth(self._hass)
            raise

    @override
    async def async_download_backup(
        self,
        backup_id: str,
        **kwargs: Any,
    ) -> AsyncIterator[bytes]:
        """Download a backup file from SFTP."""
        LOGGER.debug(
            "Establishing SFTP connection to remote host"
            " in order to download backup id: %s",
            backup_id,
        )
        try:
            # Will raise BackupAgentError if failure to authenticate or SFTP Permissions
            async with self._open_client() as client:
                return await client.iter_file(backup_id)
        except FileNotFoundError as e:
            raise BackupNotFound(
                translation_domain=BACKUP_DOMAIN,
                translation_key="backup_not_found",
                translation_placeholders={"backup_id": backup_id},
            ) from e
        except (OSError, SSHError) as e:
            raise BackupAgentError(
                translation_domain=DOMAIN,
                translation_key="download_failed",
                translation_placeholders={"backup_id": backup_id},
            ) from e

    @override
    async def async_upload_backup(
        self,
        *,
        open_stream: Callable[[], Coroutine[Any, Any, AsyncIterator[bytes]]],
        backup: AgentBackup,
        on_progress: OnProgressCallback,
        **kwargs: Any,
    ) -> None:
        """Upload a backup."""
        LOGGER.debug("Received request to upload backup: %s", backup)
        iterator = await open_stream()

        source_error: OSError | None = None

        async def read_source() -> AsyncIterator[bytes]:
            """Read the backup, and remember an error so it's not taken for SFTP's."""
            nonlocal source_error
            try:
                async for chunk in iterator:
                    yield chunk
            except OSError as err:
                source_error = err
                raise

        LOGGER.debug(
            "Establishing SFTP connection to remote host in order to upload backup"
        )

        try:
            # Will raise BackupAgentError if failure to authenticate or SFTP Permissions
            async with self._open_client() as client:
                LOGGER.debug("Uploading backup: %s", backup.backup_id)
                await client.async_upload_backup(read_source(), backup, on_progress)
        except (OSError, SSHError) as err:
            if err is source_error:
                raise
            raise BackupAgentError(
                translation_domain=DOMAIN,
                translation_key="upload_failed",
                translation_placeholders={"backup_id": backup.backup_id},
            ) from err
        LOGGER.debug("Successfully uploaded backup id: %s", backup.backup_id)

    @override
    async def async_delete_backup(
        self,
        backup_id: str,
        **kwargs: Any,
    ) -> None:
        """Delete a backup file from SFTP Storage."""
        LOGGER.debug("Received request to delete backup id: %s", backup_id)

        try:
            LOGGER.debug(
                "Establishing SFTP connection to remote host in order to delete backup"
            )
            # Will raise BackupAgentError if failure to authenticate or SFTP Permissions
            async with self._open_client() as client:
                await client.async_delete_backup(backup_id)
        except FileNotFoundError as err:
            raise BackupNotFound(
                translation_domain=BACKUP_DOMAIN,
                translation_key="backup_not_found",
                translation_placeholders={"backup_id": backup_id},
            ) from err
        except SFTPError as err:
            raise BackupAgentError(
                translation_domain=DOMAIN,
                translation_key="delete_failed",
                translation_placeholders={"backup_id": backup_id},
            ) from err

        LOGGER.debug("Successfully removed backup id: %s", backup_id)

    @override
    async def async_list_backups(self, **kwargs: Any) -> list[AgentBackup]:
        """List backups stored on SFTP Storage."""

        # Will raise BackupAgentError if failure to authenticate or SFTP Permissions
        async with self._open_client() as client:
            try:
                return await client.async_list_backups()
            except SFTPError as err:
                raise BackupAgentError(
                    translation_domain=DOMAIN,
                    translation_key="list_failed",
                ) from err

    @override
    async def async_get_backup(
        self,
        backup_id: str,
        **kwargs: Any,
    ) -> AgentBackup:
        """Return a backup."""
        backups = await self.async_list_backups()

        for backup in backups:
            if backup.backup_id == backup_id:
                LOGGER.debug("Returning backup id: %s. %s", backup_id, backup)
                return backup

        raise BackupNotFound(
            translation_domain=BACKUP_DOMAIN,
            translation_key="backup_not_found",
            translation_placeholders={"backup_id": backup_id},
        )
