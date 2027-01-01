"""Tests config_flow."""

from collections.abc import Awaitable, Callable, Generator
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any
from unittest.mock import patch

from asyncssh import (
    KeyImportError,
    SSHClientConnectionOptions,
    generate_private_key,
    read_private_key,
)
from asyncssh.misc import PermissionDenied
from asyncssh.sftp import SFTPNoSuchFile, SFTPPermissionDenied
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.sftp_storage.config_flow import (
    SFTPStorageInvalidPrivateKey,
    SFTPStorageMissingPasswordOrPkey,
)
from homeassistant.components.sftp_storage.const import (
    CONF_BACKUP_LOCATION,
    CONF_PRIVATE_KEY_FILE,
    DOMAIN,
)
from homeassistant.config_entries import SOURCE_USER
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers.storage import STORAGE_DIR

from .asyncssh_mock import async_context_manager
from .conftest import USER_INPUT, SSHClientConnectionMock

type ComponentSetup = Callable[[], Awaitable[None]]


@pytest.fixture
def mock_process_uploaded_file(hass: HomeAssistant) -> Generator[str]:
    """Mock processing an uploaded private key and return the saved key path."""
    # Ensure .storage directory exists, as it would in a real HA instance
    Path(hass.config.path(STORAGE_DIR)).mkdir(parents=True, exist_ok=True)
    with (
        patch(
            "homeassistant.components.sftp_storage.config_flow.process_uploaded_file"
        ) as mock_process_uploaded_file,
        patch("shutil.move") as mock_shutil_move,
        NamedTemporaryFile() as f,
    ):
        pkey = generate_private_key("ssh-rsa")
        f.write(pkey.export_private_key("pkcs8-pem"))
        f.flush()
        mock_process_uploaded_file.return_value.__enter__.return_value = f.name
        mock_shutil_move.return_value = f.name
        yield f.name


@pytest.mark.usefixtures("current_request_with_host")
@pytest.mark.usefixtures("mock_process_uploaded_file")
@pytest.mark.usefixtures("mock_ssh_connection")
async def test_backup_sftp_full_flow(
    hass: HomeAssistant,
) -> None:
    """Test the full backup_sftp config flow with valid user input."""

    user_input = USER_INPUT.copy()
    # Start the configuration flow
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    # The first step should be the "user" form.
    assert result["step_id"] == "user"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input
    )

    assert len(hass.config_entries.async_entries(DOMAIN)) == 1

    # Verify that a new config entry is created.
    assert result["type"] is FlowResultType.CREATE_ENTRY
    expected_title = f"{user_input[CONF_USERNAME]}@{user_input[CONF_HOST]}"
    assert result["title"] == expected_title

    # Make sure to match the `private_key_file` from entry
    user_input[CONF_PRIVATE_KEY_FILE] = result["data"][CONF_PRIVATE_KEY_FILE]

    assert result["data"] == user_input


@pytest.mark.usefixtures("current_request_with_host")
@pytest.mark.usefixtures("mock_process_uploaded_file")
@pytest.mark.usefixtures("mock_ssh_connection")
async def test_already_configured(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
) -> None:
    """Test successful failure of already added config entry."""
    config_entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["step_id"] == "user"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.parametrize(
    ("exception_type", "error_base"),
    [
        (OSError, "os_error"),
        (SFTPStorageInvalidPrivateKey, "invalid_key"),
        (PermissionDenied, "permission_denied"),
        (SFTPStorageMissingPasswordOrPkey, "key_or_password_needed"),
        (SFTPNoSuchFile, "sftp_no_such_file"),
        (SFTPPermissionDenied, "sftp_permission_denied"),
        (Exception, "unknown"),
    ],
)
@pytest.mark.usefixtures("current_request_with_host")
@pytest.mark.usefixtures("mock_process_uploaded_file")
async def test_config_flow_exceptions(
    exception_type: Exception,
    error_base: str,
    hass: HomeAssistant,
    mock_ssh_connection: SSHClientConnectionMock,
) -> None:
    """Test config flow errors and recovering from them."""

    mock_ssh_connection._sftp._mock_chdir.side_effect = exception_type("Error message.")

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["step_id"] == "user"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] and result["errors"]["base"] == error_base

    mock_ssh_connection._sftp._mock_chdir.side_effect = None
    # The uploaded key file is removed after an error, so recover with the password
    user_input = USER_INPUT.copy()
    del user_input[CONF_PRIVATE_KEY_FILE]
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.usefixtures("current_request_with_host")
@pytest.mark.usefixtures("mock_process_uploaded_file")
@pytest.mark.usefixtures("mock_ssh_connection")
async def test_config_entry_error(hass: HomeAssistant) -> None:
    """Test config flow with raised `KeyImportError`."""

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["step_id"] == "user"

    with (
        patch(
            "homeassistant.components.sftp_storage.config_flow.SSHClientConnectionOptions",
            side_effect=KeyImportError("Invalid key"),
        ),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], USER_INPUT
        )
    assert "errors" in result and result["errors"]["base"] == "invalid_key"

    user_input = USER_INPUT.copy()
    user_input[CONF_PASSWORD] = ""
    del user_input[CONF_PRIVATE_KEY_FILE]

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input
    )
    assert "errors" in result and result["errors"]["base"] == "key_or_password_needed"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.usefixtures("current_request_with_host")
@pytest.mark.usefixtures("mock_process_uploaded_file")
@pytest.mark.usefixtures("mock_ssh_connection")
async def test_relative_backup_location_rejected(
    hass: HomeAssistant,
) -> None:
    """Test that a relative backup location path is rejected."""

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["step_id"] == "user"

    user_input = USER_INPUT.copy()
    user_input[CONF_BACKUP_LOCATION] = "backups"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_BACKUP_LOCATION: "backup_location_relative"}

    # Fix the path and verify the flow succeeds
    user_input[CONF_BACKUP_LOCATION] = "/backups"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.usefixtures("mock_ssh_connection")
async def test_reconfigure_keeps_credentials(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """Test changing the username while keeping the password and private key."""
    config_entry.add_to_hass(hass)
    old_data = dict(config_entry.data)

    result = await config_entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_USERNAME: "new_user"}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert config_entry.title == "new_user@127.0.0.1"
    assert config_entry.data == {**old_data, CONF_USERNAME: "new_user"}
    assert Path(old_data[CONF_PRIVATE_KEY_FILE]).exists()


@pytest.mark.usefixtures("mock_ssh_connection")
async def test_reconfigure_new_password(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """Test that a new password replaces the password and private key."""
    config_entry.add_to_hass(hass)
    old_key_file = Path(config_entry.data[CONF_PRIVATE_KEY_FILE])

    result = await config_entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_USERNAME: "username", CONF_PASSWORD: "new_password"},
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert config_entry.data[CONF_PASSWORD] == "new_password"
    assert CONF_PRIVATE_KEY_FILE not in config_entry.data
    assert config_entry.data[CONF_HOST] == "127.0.0.1"
    assert config_entry.data[CONF_BACKUP_LOCATION] == "/backup_location"
    assert not old_key_file.exists()


@pytest.mark.usefixtures("current_request_with_host")
@pytest.mark.usefixtures("mock_process_uploaded_file")
@pytest.mark.usefixtures("mock_ssh_connection")
async def test_reconfigure_new_private_key(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """Test that a new private key replaces the password and old key file."""
    config_entry.add_to_hass(hass)
    old_key_file = Path(config_entry.data[CONF_PRIVATE_KEY_FILE])

    result = await config_entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_USERNAME: "username",
            CONF_PRIVATE_KEY_FILE: USER_INPUT[CONF_PRIVATE_KEY_FILE],
        },
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert CONF_PASSWORD not in config_entry.data
    assert config_entry.data[CONF_PRIVATE_KEY_FILE] != str(old_key_file)
    assert not old_key_file.exists()


@pytest.mark.usefixtures("current_request_with_host")
async def test_reconfigure_error_keeps_current_key(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_ssh_connection: SSHClientConnectionMock,
    mock_process_uploaded_file: str,
) -> None:
    """Test that a failed reconfigure keeps the entry and its key file."""
    config_entry.add_to_hass(hass)
    old_data = dict(config_entry.data)
    mock_ssh_connection._sftp._mock_chdir.side_effect = PermissionDenied("Denied")

    result = await config_entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_USERNAME: "new_user"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    assert result["errors"] == {"base": "permission_denied"}
    assert config_entry.data == old_data
    assert Path(old_data[CONF_PRIVATE_KEY_FILE]).exists()

    # A new key that fails is removed again, the current one stays
    new_key_file = Path(mock_process_uploaded_file)
    assert new_key_file.exists()
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_USERNAME: "new_user",
            CONF_PRIVATE_KEY_FILE: USER_INPUT[CONF_PRIVATE_KEY_FILE],
        },
    )
    assert result["errors"] == {"base": "permission_denied"}
    assert config_entry.data == old_data
    assert Path(old_data[CONF_PRIVATE_KEY_FILE]).exists()
    assert not new_key_file.exists()

    mock_ssh_connection._sftp._mock_chdir.side_effect = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_USERNAME: "new_user"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert config_entry.data == {**old_data, CONF_USERNAME: "new_user"}


def mock_connect(
    connection: SSHClientConnectionMock,
    *,
    password: str | None = None,
    public_key: bytes | None = None,
) -> Callable[..., Any]:
    """Mock a server that only accepts the given password or key."""

    @async_context_manager
    async def connect(
        *args: Any, options: SSHClientConnectionOptions, **kwargs: Any
    ) -> SSHClientConnectionMock:
        keys = [key.public_data for key in options.client_keys or ()]
        if options.password != password or keys != ([public_key] if public_key else []):
            raise PermissionDenied("Denied")
        return connection

    return connect


async def test_reauth_new_password(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_ssh_connection: SSHClientConnectionMock,
) -> None:
    """Test that a new password replaces the password and private key."""
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(config_entry, title="My NAS")
    old_data = dict(config_entry.data)
    old_key_file = Path(old_data.pop(CONF_PRIVATE_KEY_FILE))

    result = await config_entry.start_reauth_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"

    with patch(
        "homeassistant.components.sftp_storage.config_flow.connect",
        mock_connect(mock_ssh_connection, password="new_password"),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_PASSWORD: "new_password"}
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert config_entry.title == "My NAS"
    assert config_entry.data == {**old_data, CONF_PASSWORD: "new_password"}
    assert not old_key_file.exists()


@pytest.mark.usefixtures("current_request_with_host")
async def test_reauth_new_private_key(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_ssh_connection: SSHClientConnectionMock,
    mock_process_uploaded_file: str,
) -> None:
    """Test that a new private key replaces the password and old key file."""
    config_entry.add_to_hass(hass)
    old_key_file = Path(config_entry.data[CONF_PRIVATE_KEY_FILE])

    new_key = read_private_key(mock_process_uploaded_file)

    result = await config_entry.start_reauth_flow(hass)
    with patch(
        "homeassistant.components.sftp_storage.config_flow.connect",
        mock_connect(mock_ssh_connection, public_key=new_key.public_data),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_PRIVATE_KEY_FILE: USER_INPUT[CONF_PRIVATE_KEY_FILE]},
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert CONF_PASSWORD not in config_entry.data
    assert config_entry.data[CONF_PRIVATE_KEY_FILE] == mock_process_uploaded_file
    assert not old_key_file.exists()


@pytest.mark.parametrize(
    ("user_input", "connect_error", "error_base"),
    [
        ({}, None, "key_or_password_needed"),
        ({CONF_PASSWORD: "wrong_password"}, None, "permission_denied"),
        ({CONF_PASSWORD: "new_password"}, OSError("No route to host"), "os_error"),
    ],
    ids=["nothing_entered", "wrong_password", "server_offline"],
)
async def test_reauth_errors(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_ssh_connection: SSHClientConnectionMock,
    user_input: dict[str, str],
    connect_error: Exception | None,
    error_base: str,
) -> None:
    """Test that a failed login keeps the entry, and that trying again works."""
    config_entry.add_to_hass(hass)
    old_data = dict(config_entry.data)
    connect = mock_connect(mock_ssh_connection, password="new_password")

    result = await config_entry.start_reauth_flow(hass)
    with patch(
        "homeassistant.components.sftp_storage.config_flow.connect",
        side_effect=connect_error or connect,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"
    assert result["errors"] == {"base": error_base}
    assert config_entry.data == old_data
    assert Path(old_data[CONF_PRIVATE_KEY_FILE]).exists()

    with patch("homeassistant.components.sftp_storage.config_flow.connect", connect):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_PASSWORD: "new_password"}
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert config_entry.data[CONF_PASSWORD] == "new_password"
