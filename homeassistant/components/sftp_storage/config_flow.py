"""Config flow to configure the SFTP Storage integration."""

from collections.abc import Mapping
from contextlib import suppress
from pathlib import Path
import shutil
from typing import Any, cast, override

from asyncssh import KeyImportError, SSHClientConnectionOptions, connect
from asyncssh.misc import PermissionDenied
from asyncssh.sftp import SFTPNoSuchFile, SFTPPermissionDenied
import probatio

from homeassistant.components.file_upload import process_uploaded_file
from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_PORT, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.helpers.selector import (
    FileSelector,
    FileSelectorConfig,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)
from homeassistant.helpers.storage import STORAGE_DIR
from homeassistant.util.ulid import ulid

from . import SFTPConfigEntry, SFTPConfigEntryData
from .client import get_client_options
from .const import (
    CONF_BACKUP_LOCATION,
    CONF_PRIVATE_KEY_FILE,
    DEFAULT_PKEY_NAME,
    DOMAIN,
    LOGGER,
)

DATA_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_HOST): str,
        probatio.Required(CONF_PORT, default=22): int,
        probatio.Required(CONF_USERNAME): str,
        probatio.Optional(probatio.Secret(CONF_PASSWORD)): TextSelector(
            config=TextSelectorConfig(type=TextSelectorType.PASSWORD)
        ),
        probatio.Optional(CONF_PRIVATE_KEY_FILE): FileSelector(
            FileSelectorConfig(accept="*")
        ),
        probatio.Required(CONF_BACKUP_LOCATION): str,
    }
)

# Host, port and backup location identify the backup location, so only the
# credentials can be changed when reconfiguring.
RECONFIGURE_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_USERNAME): str,
        probatio.Optional(probatio.Secret(CONF_PASSWORD)): TextSelector(
            config=TextSelectorConfig(type=TextSelectorType.PASSWORD)
        ),
        probatio.Optional(CONF_PRIVATE_KEY_FILE): FileSelector(
            FileSelectorConfig(accept="*")
        ),
    }
)

REAUTH_SCHEMA = probatio.Schema(
    {
        probatio.Optional(probatio.Secret(CONF_PASSWORD)): TextSelector(
            config=TextSelectorConfig(type=TextSelectorType.PASSWORD)
        ),
        probatio.Optional(CONF_PRIVATE_KEY_FILE): FileSelector(
            FileSelectorConfig(accept="*")
        ),
    }
)


class SFTPStorageException(Exception):
    """Base exception for SFTP Storage integration."""


class SFTPStorageInvalidPrivateKey(SFTPStorageException):
    """Exception raised when user provided invalid private key file."""


class SFTPStorageMissingPasswordOrPkey(SFTPStorageException):
    """Exception raised when user did not provide password or private key file."""


class SFTPFlowHandler(ConfigFlow, domain=DOMAIN):
    """Handle an SFTP Storage config flow."""

    def __init__(self) -> None:
        """Initialize SFTP Storage Flow Handler."""
        self._client_keys: list = []

    async def _validate_auth_and_save_keyfile(
        self, user_input: dict[str, Any]
    ) -> dict[str, Any]:
        """Validate authentication input and persist uploaded key file.

        Ensures that at least one of password or private key is provided. When a
        private key is supplied, the uploaded file is saved to Home Assistant's
        config storage and `user_input[CONF_PRIVATE_KEY_FILE]` is replaced with
        the stored path.

        Returns: the possibly updated `user_input`.

        Raises:
            - SFTPStorageMissingPasswordOrPkey: Neither password
              nor private key provided
            - SFTPStorageInvalidPrivateKey: The provided private
              key has an invalid format
        """

        # If neither password nor private key is provided, error out;
        # we need at least one to perform authentication.
        if not (user_input.get(CONF_PASSWORD) or user_input.get(CONF_PRIVATE_KEY_FILE)):
            raise SFTPStorageMissingPasswordOrPkey

        if key_file := user_input.get(CONF_PRIVATE_KEY_FILE):
            client_key = await save_uploaded_pkey_file(self.hass, cast(str, key_file))

            LOGGER.debug("Saved client key: %s", client_key)
            user_input[CONF_PRIVATE_KEY_FILE] = client_key

        return user_input

    async def _async_validate_input(
        self,
        user_input: dict[str, Any],
        placeholders: dict[str, str],
        *,
        save_key_file: bool = True,
    ) -> tuple[dict[str, Any], dict[str, str]]:
        """Check that the server, credentials and backup location work.

        Returns: the possibly updated `user_input`, and the form errors.
        """
        errors: dict[str, str] = {}
        saved_key_file: str | None = None
        try:
            if save_key_file:
                # Validate auth input and save uploaded key file if provided
                user_input = await self._validate_auth_and_save_keyfile(user_input)
                saved_key_file = user_input.get(CONF_PRIVATE_KEY_FILE)

            # Create a session using your credentials
            user_config = SFTPConfigEntryData(
                host=user_input[CONF_HOST],
                port=user_input[CONF_PORT],
                username=user_input[CONF_USERNAME],
                password=user_input.get(CONF_PASSWORD),
                private_key_file=user_input.get(CONF_PRIVATE_KEY_FILE),
                backup_location=user_input[CONF_BACKUP_LOCATION],
            )

            placeholders["backup_location"] = user_config.backup_location

            # Raises:
            # - OSError, if host or port are not correct.
            # - SFTPStorageInvalidPrivateKey, if private key is not valid format.
            # - asyncssh.misc.PermissionDenied, if credentials are not correct.
            # - SFTPStorageMissingPasswordOrPkey, if password
            #   and private key are not provided.
            # - asyncssh.sftp.SFTPNoSuchFile, if directory does not exist.
            # - asyncssh.sftp.SFTPPermissionDenied,
            #   if we don't have access to said directory
            async with (
                connect(
                    host=user_config.host,
                    port=user_config.port,
                    options=await self.hass.async_add_executor_job(
                        get_client_options, user_config
                    ),
                ) as ssh,
                ssh.start_sftp_client() as sftp,
            ):
                await sftp.chdir(user_config.backup_location)
                await sftp.listdir()

            LOGGER.debug(
                "Will register SFTP Storage agent with user@host %s@%s",
                user_config.host,
                user_config.username,
            )

        except OSError as e:
            LOGGER.exception(e)
            placeholders["error_message"] = str(e)
            errors["base"] = "os_error"
        except SFTPStorageInvalidPrivateKey:
            errors["base"] = "invalid_key"
        except PermissionDenied as e:
            placeholders["error_message"] = str(e)
            errors["base"] = "permission_denied"
        except SFTPStorageMissingPasswordOrPkey:
            errors["base"] = "key_or_password_needed"
        except SFTPNoSuchFile:
            errors["base"] = "sftp_no_such_file"
        except SFTPPermissionDenied:
            errors["base"] = "sftp_permission_denied"
        except Exception as e:  # noqa: BLE001
            LOGGER.exception(e)
            placeholders["error_message"] = str(e)
            placeholders["exception"] = type(e).__name__
            errors["base"] = "unknown"
        finally:
            # We remove the saved private key file if any error occurred.
            if errors and saved_key_file:
                await self.hass.async_add_executor_job(_remove_key_file, saved_key_file)

        return user_input, errors

    @override
    async def async_step_user(
        self,
        user_input: dict[str, Any] | None = None,
        step_id: str = "user",
    ) -> ConfigFlowResult:
        """Handle a flow initiated by the user."""
        errors: dict[str, str] = {}
        placeholders: dict[str, str] = {}

        if user_input is not None:
            LOGGER.debug("Source: %s", self.source)

            self._async_abort_entries_match(
                {
                    CONF_HOST: user_input[CONF_HOST],
                    CONF_PORT: user_input[CONF_PORT],
                    CONF_BACKUP_LOCATION: user_input[CONF_BACKUP_LOCATION],
                }
            )

            if not user_input[CONF_BACKUP_LOCATION].startswith("/"):
                errors[CONF_BACKUP_LOCATION] = "backup_location_relative"
                return self.async_show_form(
                    step_id=step_id,
                    data_schema=self.add_suggested_values_to_schema(
                        DATA_SCHEMA, user_input
                    ),
                    description_placeholders=placeholders,
                    errors=errors,
                )

            user_input, errors = await self._async_validate_input(
                user_input, placeholders
            )
            if not errors:
                return self.async_create_entry(
                    title=f"{user_input[CONF_USERNAME]}@{user_input[CONF_HOST]}",
                    data=user_input,
                )

        if user_input:
            user_input.pop(CONF_PRIVATE_KEY_FILE, None)

        return self.async_show_form(
            step_id=step_id,
            data_schema=self.add_suggested_values_to_schema(DATA_SCHEMA, user_input),
            description_placeholders=placeholders,
            errors=errors,
        )

    async def _async_save_login(
        self, entry: SFTPConfigEntry, *, title: str, data: dict[str, Any]
    ) -> ConfigFlowResult:
        """Save the login, and remove a private key file it no longer uses."""
        old_key_file = entry.data.get(CONF_PRIVATE_KEY_FILE)
        if old_key_file and old_key_file != data.get(CONF_PRIVATE_KEY_FILE):
            await self.hass.async_add_executor_job(_remove_key_file, old_key_file)
        return self.async_update_reload_and_abort(entry, title=title, data=data)

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Ask for a new login when the server no longer accepts the current one."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Change the password or private key."""
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        placeholders: dict[str, str] = {
            "username": entry.data[CONF_USERNAME],
            "host": entry.data[CONF_HOST],
        }

        if user_input is not None:
            new_data, errors = await self._async_validate_input(
                {
                    CONF_HOST: entry.data[CONF_HOST],
                    CONF_PORT: entry.data[CONF_PORT],
                    CONF_USERNAME: entry.data[CONF_USERNAME],
                    CONF_BACKUP_LOCATION: entry.data[CONF_BACKUP_LOCATION],
                    **user_input,
                },
                placeholders,
            )
            if not errors:
                return await self._async_save_login(
                    entry, title=entry.title, data=new_data
                )

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=REAUTH_SCHEMA,
            description_placeholders=placeholders,
            errors=errors,
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Change the username, password or private key."""
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}
        placeholders: dict[str, str] = {
            "host": entry.data[CONF_HOST],
            "backup_location": entry.data[CONF_BACKUP_LOCATION],
        }

        if user_input is not None:
            new_data = {
                CONF_HOST: entry.data[CONF_HOST],
                CONF_PORT: entry.data[CONF_PORT],
                CONF_BACKUP_LOCATION: entry.data[CONF_BACKUP_LOCATION],
                **user_input,
            }
            # Leaving both empty keeps the current password and private key
            keep_credentials = not (
                user_input.get(CONF_PASSWORD) or user_input.get(CONF_PRIVATE_KEY_FILE)
            )
            if keep_credentials:
                for key in (CONF_PASSWORD, CONF_PRIVATE_KEY_FILE):
                    if entry.data.get(key):
                        new_data[key] = entry.data[key]

            new_data, errors = await self._async_validate_input(
                new_data, placeholders, save_key_file=not keep_credentials
            )
            if not errors:
                return await self._async_save_login(
                    entry,
                    title=f"{new_data[CONF_USERNAME]}@{new_data[CONF_HOST]}",
                    data=new_data,
                )

        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(
                RECONFIGURE_SCHEMA,
                {CONF_USERNAME: entry.data[CONF_USERNAME]}
                if user_input is None
                else {CONF_USERNAME: user_input[CONF_USERNAME]},
            ),
            description_placeholders=placeholders,
            errors=errors,
        )


def _remove_key_file(key_file: str) -> None:
    """Remove a saved private key file, and its directory if now empty."""
    keyfile = Path(key_file)
    keyfile.unlink(missing_ok=True)
    with suppress(OSError):
        keyfile.parent.rmdir()


async def save_uploaded_pkey_file(hass: HomeAssistant, uploaded_file_id: str) -> str:
    """Validate the uploaded private key and move it to the storage directory.

    Return a string representing a path to private key file.
    Raises SFTPStorageInvalidPrivateKey if the file is invalid.
    """

    def _process_upload() -> str:
        with process_uploaded_file(hass, uploaded_file_id) as file_path:
            try:
                # Initializing this will verify if private key is in correct format
                SSHClientConnectionOptions(client_keys=[file_path])
            except KeyImportError as err:
                LOGGER.debug(err)
                raise SFTPStorageInvalidPrivateKey from err

            dest_path = Path(hass.config.path(STORAGE_DIR, DOMAIN))
            dest_file = dest_path / f".{ulid()}_{DEFAULT_PKEY_NAME}"

            # Create parent directory
            dest_file.parent.mkdir(exist_ok=True)
            return str(shutil.move(file_path, dest_file))

    return await hass.async_add_executor_job(_process_upload)
