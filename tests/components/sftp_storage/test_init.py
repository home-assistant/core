"""Tests for SFTP Storage."""

from pathlib import Path
from unittest.mock import MagicMock, patch

from asyncssh.misc import ChannelOpenError, ConnectionLost, PermissionDenied
from asyncssh.sftp import SFTPConnectionLost, SFTPPermissionDenied
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.sftp_storage import (
    SFTPConfigEntryData,
    client as sftp_client,
)
from homeassistant.components.sftp_storage.const import DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_PORT, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.util.ulid import ulid

from .asyncssh_mock import SSHClientConnectionMock
from .conftest import (
    CONF_BACKUP_LOCATION,
    CONF_PRIVATE_KEY_FILE,
    USER_INPUT,
    ComponentSetup,
    create_private_key_file,
)


@pytest.mark.usefixtures("mock_ssh_connection")
async def test_setup_and_unload(
    hass: HomeAssistant,
    setup_integration: ComponentSetup,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test successful setup and unload."""

    # Patch the `exists` function of Path so that we can also
    # test the `homeassistant.components.sftp_storage.client.get_client_keys()` function
    with (
        patch(
            "homeassistant.components.sftp_storage.client.SSHClientConnectionOptions"
        ),
        patch("pathlib.Path.exists", return_value=True),
    ):
        await setup_integration()

    entries = hass.config_entries.async_entries(DOMAIN)
    assert len(entries) == 1
    assert entries[0].state is ConfigEntryState.LOADED

    await hass.config_entries.async_unload(entries[0].entry_id)

    assert entries[0].state is ConfigEntryState.NOT_LOADED
    assert (
        f"Unloading {DOMAIN} integration for host"
        f" {entries[0].data[CONF_USERNAME]}@{entries[0].data[CONF_HOST]}"
        in caplog.messages
    )


async def test_setup_closes_connection(
    mock_ssh_connection: SSHClientConnectionMock,
    hass: HomeAssistant,
    setup_integration: ComponentSetup,
) -> None:
    """Test that the connection opened to check the server during setup is closed."""
    with patch.object(mock_ssh_connection, "close", MagicMock()) as mock_close:
        await setup_integration()

    entries = hass.config_entries.async_entries(DOMAIN)
    assert entries[0].state is ConfigEntryState.LOADED
    mock_close.assert_called_once()


@pytest.mark.usefixtures("mock_ssh_connection")
async def test_setup_with_only_a_password_uses_no_keys(hass: HomeAssistant) -> None:
    """Test the keys in the home directory are not tried without a private key."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        data={k: v for k, v in USER_INPUT.items() if k != CONF_PRIVATE_KEY_FILE},
    )
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)

    options = sftp_client.connect.call_args.kwargs["options"]
    assert options.password == "password"
    assert options.client_keys is None


async def test_setup_error(
    mock_ssh_connection: SSHClientConnectionMock,
    hass: HomeAssistant,
    setup_integration: ComponentSetup,
) -> None:
    """Test setup error."""
    mock_ssh_connection._sftp._mock_chdir.side_effect = SFTPPermissionDenied(
        "Error message"
    )
    await setup_integration()

    entries = hass.config_entries.async_entries(DOMAIN)
    assert len(entries) == 1
    assert entries[0].state is ConfigEntryState.SETUP_ERROR


@pytest.mark.parametrize(
    "connect_error",
    [OSError("Error message"), ConnectionLost("Connection lost")],
    ids=["oserror", "connection_lost"],
)
async def test_setup_connection_error_is_retried(
    hass: HomeAssistant,
    setup_integration: ComponentSetup,
    caplog: pytest.LogCaptureFixture,
    connect_error: Exception,
) -> None:
    """Test that a connection failure leaves the entry in a retrying state."""
    with patch(
        "homeassistant.components.sftp_storage.client.connect",
        side_effect=connect_error,
    ):
        await setup_integration()

    entries = hass.config_entries.async_entries(DOMAIN)
    assert len(entries) == 1
    assert entries[0].state is ConfigEntryState.SETUP_RETRY
    assert "Cannot connect to the SSH server 127.0.0.1" in caplog.text


@pytest.mark.parametrize(
    "sftp_error",
    [ChannelOpenError(1, "Channel open failed"), SFTPConnectionLost("Connection lost")],
    ids=["channel_open_error", "sftp_connection_lost"],
)
async def test_setup_sftp_session_error_is_retried(
    mock_ssh_connection: SSHClientConnectionMock,
    hass: HomeAssistant,
    setup_integration: ComponentSetup,
    caplog: pytest.LogCaptureFixture,
    sftp_error: Exception,
) -> None:
    """Test that losing the session after connecting is also retried."""
    mock_ssh_connection._sftp._mock_chdir.side_effect = sftp_error
    with patch.object(mock_ssh_connection, "close", MagicMock()) as mock_close:
        await setup_integration()

    # The SSH connection made before the SFTP session failed is closed
    mock_close.assert_called_once()

    entries = hass.config_entries.async_entries(DOMAIN)
    assert len(entries) == 1
    assert entries[0].state is ConfigEntryState.SETUP_RETRY
    assert "Cannot open an SFTP session on 127.0.0.1" in caplog.text


async def test_setup_invalid_credentials(
    hass: HomeAssistant,
    setup_integration: ComponentSetup,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test that rejected credentials are not retried."""
    with patch(
        "homeassistant.components.sftp_storage.client.connect",
        side_effect=PermissionDenied("Permission denied"),
    ):
        await setup_integration()

    entries = hass.config_entries.async_entries(DOMAIN)
    assert len(entries) == 1
    assert entries[0].state is ConfigEntryState.SETUP_ERROR
    assert (
        "Authentication failed for username@127.0.0.1."
        " Check the password or private key" in caplog.text
    )


async def test_async_remove_entry(
    hass: HomeAssistant,
    setup_integration: ComponentSetup,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test async_remove_entry."""
    # Setup default config entry
    await setup_integration()

    # Setup additional config entry
    agent_id = ulid()
    private_key = create_private_key_file(hass)
    new_config_entry = MockConfigEntry(
        domain=DOMAIN,
        entry_id=agent_id,
        unique_id=agent_id,
        title="another@192.168.0.100",
        data={
            CONF_HOST: "127.0.0.1",
            CONF_PORT: 22,
            CONF_USERNAME: "another",
            CONF_PASSWORD: "password",
            CONF_PRIVATE_KEY_FILE: str(private_key),
            CONF_BACKUP_LOCATION: "backup_location",
        },
    )
    new_config_entry.add_to_hass(hass)
    await setup_integration(new_config_entry)
    entries = hass.config_entries.async_entries(DOMAIN)
    assert len(entries) == 2

    config_entry = entries[0]
    private_key = Path(config_entry.data[CONF_PRIVATE_KEY_FILE])
    new_private_key = Path(new_config_entry.data[CONF_PRIVATE_KEY_FILE])

    # Make sure private keys from both configs exists
    assert private_key.parent == new_private_key.parent
    assert private_key.exists()
    assert new_private_key.exists()

    # Remove first config entry - the private key from second will
    # still be in filesystem as well as integration storage directory
    assert await hass.config_entries.async_remove(config_entry.entry_id)
    assert not private_key.exists()
    assert new_private_key.exists()
    assert new_private_key.parent.exists()
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1

    # Remove the second config entry, ensuring all files and
    # integration storage directory removed.
    assert await hass.config_entries.async_remove(new_config_entry.entry_id)
    assert not new_private_key.exists()
    assert not new_private_key.parent.exists()
    assert (
        f"Removed storage directory for {DOMAIN} integration for host another@127.0.0.1"
        in caplog.text
    )

    assert hass.config_entries.async_entries(DOMAIN) == []
    assert config_entry.state is ConfigEntryState.NOT_LOADED


@pytest.mark.parametrize(
    ("patch_target", "expected_logs"),
    [
        (
            "os.unlink",
            [
                "Failed to remove private key",
                f"Storage directory for {DOMAIN} integration is not empty",
            ],
        ),
        ("os.rmdir", ["Error occurred while removing directory"]),
    ],
)
async def test_async_remove_entry_errors(
    patch_target: str,
    expected_logs: list[str],
    hass: HomeAssistant,
    setup_integration: ComponentSetup,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test async_remove_entry."""
    # Setup default config entry
    await setup_integration()
    entries = hass.config_entries.async_entries(DOMAIN)
    assert len(entries) == 1

    config_entry = entries[0]

    with patch(patch_target, side_effect=OSError(13, "Permission denied")):
        await hass.config_entries.async_remove(config_entry.entry_id)
        for logline in expected_logs:
            assert logline in caplog.text


async def test_config_entry_data_password_hidden() -> None:
    """Test hiding password in `SFTPConfigEntryData` string representation."""
    user_input = USER_INPUT.copy()
    entry_data = SFTPConfigEntryData(**user_input)
    assert "password=" not in str(entry_data)
