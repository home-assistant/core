"""Client for SFTP Storage integration."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import suppress
from dataclasses import dataclass
import json
from types import TracebackType
from typing import TYPE_CHECKING, Self

from asyncssh import (
    SFTPClient,
    SFTPClientFile,
    SSHClientConnection,
    SSHClientConnectionOptions,
    connect,
)
from asyncssh.misc import Error as SSHError, PermissionDenied
from asyncssh.sftp import SFTPNoSuchFile, SFTPPermissionDenied

from homeassistant.components.backup import (
    AgentBackup,
    BackupAgentError,
    OnProgressCallback,
    suggested_filename,
)
from homeassistant.core import HomeAssistant
from homeassistant.util.async_iterator import ResourceChunkIterator

from .const import BUF_SIZE, DOMAIN, LOGGER

if TYPE_CHECKING:
    from . import SFTPConfigEntry, SFTPConfigEntryData

CLEANUP_TIMEOUT = 60


class SFTPAuthenticationError(BackupAgentError):
    """Error raised when the SSH server does not accept the login."""


class SFTPConnectionError(BackupAgentError):
    """Error raised when the SSH connection could not be established."""


def get_client_options(cfg: SFTPConfigEntryData) -> SSHClientConnectionOptions:
    """Get `SSHClientConnectionOptions` for use with `hass.async_add_executor_job`."""

    return SSHClientConnectionOptions(
        known_hosts=None,
        username=cfg.username,
        password=cfg.password,
        client_keys=cfg.private_key_file,
    )


class RemoteFileReader:
    """Read a remote file located in SFTP Server over its own SSH connection.

    The connection is opened on the first read, so it outlives the
    `BackupAgentClient` which created the reader.
    """

    def __init__(
        self,
        cfg: SFTPConfigEntry,
        hass: HomeAssistant,
        backup_id: str,
        file_path: str,
        buffer_size: int = BUF_SIZE,
    ) -> None:
        """Initialize `RemoteFileReader`."""
        self.cfg: SFTPConfigEntry = cfg
        self.hass: HomeAssistant = hass
        self.backup_id: str = backup_id
        self.file_path: str = file_path
        self.buffer_size = buffer_size
        self._client: BackupAgentClient | None = None
        self._fileobj: SFTPClientFile | None = None
        self._closed = False

    async def _open(self) -> SFTPClientFile | None:
        """Open the SSH connection and the remote file."""
        LOGGER.debug("Opening file: %s", self.file_path)
        self._client = client = BackupAgentClient(self.cfg, self.hass)
        try:
            await client.open()
            self._fileobj = await client.sftp.open(self.file_path, "rb")
        finally:
            # Closing while opening can't close a connection which isn't made yet
            if self._closed:
                client.abort()
        if self._closed:
            return None
        return self._fileobj

    async def read(self) -> bytes:
        """Read the next chunk, empty bytes at the end of the file."""
        try:
            if (fileobj := self._fileobj) is None and (
                fileobj := await self._open()
            ) is None:
                return b""
            return await fileobj.read(self.buffer_size)
        except (OSError, SSHError) as e:
            raise BackupAgentError(
                translation_domain=DOMAIN,
                translation_key="download_failed",
                translation_placeholders={"backup_id": self.backup_id},
            ) from e

    def abort(self) -> None:
        """Close the SSH connection without waiting."""
        self._closed = True
        if self._client is not None:
            self._client.abort()

    async def aclose(self) -> None:
        """Close the remote file and the SSH connection."""
        self._closed = True
        if (client := self._client) is None:
            return
        if self._fileobj is not None:
            await self._fileobj.close()
        await client.close()


@dataclass(kw_only=True)
class BackupMetadata:
    """Represent single backup file metadata."""

    file_path: str
    metadata: dict[str, str | dict[str, list[str]]]
    metadata_file: str


class BackupAgentClient:
    """Helper class that manages SSH and SFTP Server connections."""

    def __init__(
        self,
        config: SFTPConfigEntry,
        hass: HomeAssistant,
        data: SFTPConfigEntryData | None = None,
    ) -> None:
        """Initialize `BackupAgentClient`."""
        self.cfg: SFTPConfigEntry = config
        # Kept, as the config entry may be changed or unloaded during an upload
        self._data: SFTPConfigEntryData = data or config.runtime_data
        self.hass: HomeAssistant = hass
        self._ssh: SSHClientConnection | None = None
        self._sftp: SFTPClient | None = None
        LOGGER.debug("Initialized with config: %s", self._data)

    @property
    def sftp(self) -> SFTPClient:
        """Return the SFTP client of an open connection."""
        if self._sftp is None:
            raise RuntimeError("The SFTP connection is not open")
        return self._sftp

    async def __aenter__(self) -> Self:
        """Async context manager entrypoint."""
        try:
            return await self.open()
        except BaseException:
            # `__aexit__` is not called when entering fails
            await self.close()
            raise

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        """Async Context Manager exit routine."""
        if self._sftp:
            self._sftp.exit()
            await self._sftp.wait_closed()

        if self._ssh:
            self._ssh.close()

            await self._ssh.wait_closed()

    async def _load_metadata(self, backup_id: str) -> BackupMetadata:
        """Return `BackupMetadata` object`.

        Raises:
        ------
        `FileNotFoundError` -- if metadata file is not found.

        """

        # Test for metadata file existence.
        metadata_file = (
            f"{self.cfg.runtime_data.backup_location}/.{backup_id}.metadata.json"
        )
        if not await self.sftp.exists(metadata_file):
            raise FileNotFoundError(
                f"Metadata file not found at remote location: {metadata_file}"
            )

        async with self.sftp.open(metadata_file, "r") as f:
            return BackupMetadata(
                **json.loads(await f.read()), metadata_file=metadata_file
            )

    async def async_delete_backup(self, backup_id: str) -> None:
        """Delete backup archive.

        Raises:
        ------
        `FileNotFoundError` -- if either metadata file or archive is not found.

        """

        metadata: BackupMetadata = await self._load_metadata(backup_id)

        # If for whatever reason, archive does not exist but metadata file does,
        # remove the metadata file.
        if not await self.sftp.exists(metadata.file_path):
            await self.sftp.unlink(metadata.metadata_file)
            raise FileNotFoundError(
                "File at provided remote location:"
                f" {metadata.file_path} does not exist."
            )

        LOGGER.debug("Removing file at path: %s", metadata.file_path)
        await self.sftp.unlink(metadata.file_path)
        LOGGER.debug("Removing metadata at path: %s", metadata.metadata_file)
        await self.sftp.unlink(metadata.metadata_file)

    async def async_list_backups(self) -> list[AgentBackup]:
        """Iterate through metadata files and return a list of `AgentBackup` objects."""

        backups: list[AgentBackup] = []

        for file in await self.list_backup_location():
            LOGGER.debug(
                "Evaluating metadata file at remote location: %s@%s:%s",
                self.cfg.runtime_data.username,
                self.cfg.runtime_data.host,
                file,
            )

            try:
                async with self.sftp.open(file, "r") as rfile:
                    metadata = BackupMetadata(
                        **json.loads(await rfile.read()), metadata_file=file
                    )
                    backups.append(AgentBackup.from_dict(metadata.metadata))
            except (json.JSONDecodeError, TypeError) as e:
                LOGGER.error(
                    "Failed to load backup metadata from file: %s. %s", file, str(e)
                )
                continue

        return backups

    async def async_upload_backup(
        self,
        iterator: AsyncIterator[bytes],
        backup: AgentBackup,
        on_progress: OnProgressCallback,
    ) -> None:
        """Accept `iterator` as bytes iterator and write backup archive."""

        location = self._data.backup_location
        file_path = f"{location}/{suggested_filename(backup)}"
        metadata_path = f"{location}/.{backup.backup_id}.metadata.json"
        bytes_uploaded = 0
        # Only files this upload opened, and so truncated, may be deleted if it fails
        written_files: list[str] = []
        # The upload may fail because its own connection was lost
        cleanup_client = BackupAgentClient(self.cfg, self.hass, self._data)
        try:
            async with self.sftp.open(file_path, "wb") as f:
                written_files.append(file_path)
                async for b in iterator:
                    await f.write(b)
                    bytes_uploaded += len(b)
                    on_progress(bytes_uploaded=bytes_uploaded)

            LOGGER.debug("Writing backup metadata")
            metadata: dict[str, str | dict[str, list[str]]] = {
                "file_path": file_path,
                "metadata": backup.as_dict(),
            }
            async with self.sftp.open(metadata_path, "w") as f:
                written_files.append(metadata_path)
                await f.write(json.dumps(metadata))
        except BaseException:
            if written_files:
                await cleanup_client._async_delete_failed_upload(
                    written_files, metadata_path
                )
            raise

    async def _async_delete_failed_upload(
        self, files: list[str], metadata_path: str
    ) -> None:
        """Delete the files of a failed upload, as they are never listed as a backup."""
        try:
            async with asyncio.timeout(CLEANUP_TIMEOUT):
                await self.open()
                # Keep the archive if the metadata on the server lists it
                with suppress(SFTPNoSuchFile, TypeError, ValueError):
                    # Not a context manager, as its exit could outlast the timeout
                    metadata_file = await self.sftp.open(metadata_path, "r")
                    content = await metadata_file.read()
                    await metadata_file.close()
                    metadata = BackupMetadata(
                        **json.loads(content), metadata_file=metadata_path
                    )
                    if metadata.file_path in files:
                        return
                for file in files:
                    with suppress(SFTPNoSuchFile):
                        await self.sftp.unlink(file)
        except BackupAgentError, OSError, SSHError:
            LOGGER.warning(
                "Failed to delete a partially uploaded backup, manual deletion from"
                " the SFTP server may be required: %s",
                ", ".join(files),
                exc_info=True,
            )
        finally:
            # Closing gracefully could wait forever for a server which stopped responding
            self.abort()

    async def close(self) -> None:
        """Close the `BackupAgentClient` context manager."""
        await self.__aexit__(None, None, None)

    def abort(self) -> None:
        """Close the SSH connection, and with it the SFTP session, without waiting."""
        if self._ssh:
            self._ssh.close()

    async def iter_file(self, backup_id: str) -> ResourceChunkIterator:
        """Return an async iterator over the backup archive.

        Raises:
        ------
        - `FileNotFoundError` -- if metadata or backup archive is not found.

        """

        metadata: BackupMetadata = await self._load_metadata(backup_id)
        if not await self.sftp.exists(metadata.file_path):
            raise FileNotFoundError("Backup archive not found on remote location.")
        reader = RemoteFileReader(
            self.cfg, self.hass, backup_id, metadata.file_path, BUF_SIZE
        )
        return ResourceChunkIterator(
            reader.read, close=reader.abort, aclose=reader.aclose
        )

    async def list_backup_location(self) -> list[str]:
        """Return a list of `*.metadata.json` files located in backup location."""
        files = []
        LOGGER.debug(
            "Changing directory to: `%s`", self.cfg.runtime_data.backup_location
        )
        await self.sftp.chdir(self.cfg.runtime_data.backup_location)

        for file in await self.sftp.listdir():
            LOGGER.debug(
                "Checking if file: `%s/%s` is metadata file",
                self.cfg.runtime_data.backup_location,
                file,
            )
            if file.endswith(".metadata.json"):
                LOGGER.debug("Found metadata file: `%s`", file)
                files.append(f"{self.cfg.runtime_data.backup_location}/{file}")
        return files

    async def open(self) -> Self:
        """Return initialized `BackupAgentClient`.

        This is to avoid calling `__aenter__` dunder method.
        """

        # Configure SSH Client Connection
        try:
            self._ssh = await connect(
                host=self._data.host,
                port=self._data.port,
                options=await self.hass.async_add_executor_job(
                    get_client_options, self._data
                ),
            )
        except PermissionDenied as e:
            # The entry may have been reloaded or unloaded while waiting for the server
            if self._data is getattr(self.cfg, "runtime_data", None):
                self.cfg.async_start_reauth(self.hass)
            raise SFTPAuthenticationError(
                translation_domain=DOMAIN,
                translation_key="invalid_auth",
                translation_placeholders={
                    "username": self._data.username,
                    "host": self._data.host,
                },
            ) from e
        except (OSError, SSHError) as e:
            raise SFTPConnectionError(
                translation_domain=DOMAIN,
                translation_key="cannot_connect",
                translation_placeholders={
                    "host": self._data.host,
                },
            ) from e

        # Configure SFTP Client Connection
        try:
            self._sftp = await self._ssh.start_sftp_client()
            await self._sftp.chdir(self._data.backup_location)
        except (SFTPNoSuchFile, SFTPPermissionDenied) as e:
            raise BackupAgentError(
                translation_domain=DOMAIN,
                translation_key="backup_location_unavailable",
                translation_placeholders={
                    "backup_location": self._data.backup_location,
                    "host": self._data.host,
                },
            ) from e
        except (OSError, SSHError) as e:
            raise SFTPConnectionError(
                translation_domain=DOMAIN,
                translation_key="sftp_session_failed",
                translation_placeholders={
                    "host": self._data.host,
                },
            ) from e

        return self
