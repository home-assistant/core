"""Tests for the TrueNAS integration setup."""

from dataclasses import replace
from unittest.mock import AsyncMock, MagicMock

from aiotruenas import (
    TrueNASAuthenticationError,
    TrueNASCallError,
    TrueNASConnectionRefusedError,
)
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.truenas_ce.const import DOMAIN
from homeassistant.components.truenas_ce.coordinator import SCAN_INTERVAL
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_HOST, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr

from . import setup_integration
from .const import SYSTEM_ID, SYSTEM_INFO


@pytest.mark.usefixtures("mock_truenas_system")
async def test_setup_and_unload(
    hass: HomeAssistant,
    mock_truenas_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test setting up and unloading a config entry."""
    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    mock_truenas_client.assert_called_once_with(
        "192.168.1.10", "1-abcdef", verify_ssl=False, username=None
    )

    await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED
    mock_truenas_client.return_value.close.assert_awaited_once()


@pytest.mark.usefixtures("mock_truenas_client")
async def test_device_version_kept_when_unknown(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    freezer: FrozenDateTimeFactory,
    mock_truenas_system: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a poll without a version keeps the version already shown."""
    await setup_integration(hass, mock_config_entry)

    mock_truenas_system.get_system_info.return_value = replace(
        SYSTEM_INFO, version=None
    )
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, SYSTEM_ID), mock_config_entry.entry_id
    )
    assert device is not None
    assert device.sw_version == SYSTEM_INFO.version


@pytest.mark.usefixtures("mock_truenas_client")
async def test_device_version_kept_on_reload_without_version(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_truenas_system: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a reload without a version does not clear the device's version."""
    await setup_integration(hass, mock_config_entry)

    mock_truenas_system.get_system_info.return_value = replace(
        SYSTEM_INFO, version=None
    )
    assert await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, SYSTEM_ID), mock_config_entry.entry_id
    )
    assert device is not None
    assert device.sw_version == SYSTEM_INFO.version


@pytest.mark.usefixtures("mock_truenas_client")
async def test_device_version_follows_update(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    freezer: FrozenDateTimeFactory,
    mock_truenas_system: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the device shows the new version after TrueNAS was updated."""
    await setup_integration(hass, mock_config_entry)

    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, SYSTEM_ID), mock_config_entry.entry_id
    )
    assert device is not None
    assert device.sw_version == SYSTEM_INFO.version

    mock_truenas_system.get_system_info.return_value = replace(
        SYSTEM_INFO, version="25.10.2"
    )
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, SYSTEM_ID), mock_config_entry.entry_id
    )
    assert device is not None
    assert device.sw_version == "25.10.2"


@pytest.mark.usefixtures("mock_truenas_system")
async def test_setup_passes_stored_username(
    hass: HomeAssistant,
    mock_truenas_client: MagicMock,
    mock_config_entry_with_username: MockConfigEntry,
) -> None:
    """Test the stored username is handed to the client for the login."""
    await setup_integration(hass, mock_config_entry_with_username)

    assert mock_config_entry_with_username.state is ConfigEntryState.LOADED
    mock_truenas_client.assert_called_once_with(
        "192.168.1.10", "1-abcdef", verify_ssl=False, username="admin"
    )


@pytest.mark.usefixtures("mock_truenas_system")
async def test_setup_stores_username_learned_by_client(
    hass: HomeAssistant,
    mock_truenas_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a username the client looked up is stored for later logins."""
    mock_truenas_client.return_value.username = "admin"

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.data[CONF_USERNAME] == "admin"


@pytest.mark.usefixtures("mock_truenas_system")
async def test_setup_keeps_stored_username(
    hass: HomeAssistant,
    mock_truenas_client: MagicMock,
    mock_config_entry_with_username: MockConfigEntry,
) -> None:
    """Test a username that is already stored is not overwritten."""
    mock_truenas_client.return_value.username = "someone-else"

    await setup_integration(hass, mock_config_entry_with_username)

    assert mock_config_entry_with_username.data[CONF_USERNAME] == "admin"


@pytest.mark.usefixtures("mock_truenas_system")
async def test_setup_stores_no_unknown_username(
    hass: HomeAssistant,
    mock_truenas_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test nothing is stored while the client has not learned a username."""
    mock_truenas_client.return_value.username = None

    await setup_integration(hass, mock_config_entry)

    assert CONF_USERNAME not in mock_config_entry.data


@pytest.mark.usefixtures("mock_truenas_client", "mock_truenas_system")
async def test_device_info(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test the TrueNAS device."""
    await setup_integration(hass, mock_config_entry)

    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, SYSTEM_ID), mock_config_entry.entry_id
    )
    assert device == snapshot


@pytest.mark.usefixtures("mock_truenas_client", "mock_truenas_system")
@pytest.mark.parametrize(
    ("host", "url"),
    [
        ("fd00::1", "https://[fd00::1]"),
        ("[fd00::1]", "https://[fd00::1]"),
        ("nas.local:8443", "https://nas.local:8443"),
    ],
)
async def test_device_configuration_url(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    host: str,
    url: str,
) -> None:
    """Test the link to the TrueNAS web interface is a valid URL."""
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry, data={**mock_config_entry.data, CONF_HOST: host}
    )
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, SYSTEM_ID), mock_config_entry.entry_id
    )
    assert device is not None
    assert device.configuration_url == url


@pytest.mark.parametrize(
    ("exception", "state", "reason"),
    [
        (
            TrueNASConnectionRefusedError("refused"),
            ConfigEntryState.SETUP_RETRY,
            "update_failed",
        ),
        (
            TrueNASCallError("failed", errname="EFAULT"),
            ConfigEntryState.SETUP_RETRY,
            "update_failed",
        ),
        (
            TrueNASAuthenticationError("rejected"),
            ConfigEntryState.SETUP_ERROR,
            "invalid_auth",
        ),
        (
            TrueNASCallError("denied", errname="EACCES"),
            ConfigEntryState.SETUP_ERROR,
            "permission_denied",
        ),
    ],
)
async def test_setup_failure(
    hass: HomeAssistant,
    mock_truenas_client: MagicMock,
    mock_truenas_system: AsyncMock,
    mock_config_entry: MockConfigEntry,
    exception: Exception,
    state: ConfigEntryState,
    reason: str,
) -> None:
    """Test a failing first refresh and that the connection is closed."""
    mock_truenas_system.get_system_info.side_effect = exception

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is state
    assert mock_config_entry.error_reason_translation_key == reason
    mock_truenas_client.return_value.close.assert_awaited_once()


@pytest.mark.usefixtures("mock_truenas_system")
async def test_setup_connect_failure(
    hass: HomeAssistant,
    mock_truenas_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a failing connection is retried."""
    mock_truenas_client.return_value.connect.side_effect = (
        TrueNASConnectionRefusedError("refused")
    )

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
