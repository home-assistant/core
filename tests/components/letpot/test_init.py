"""Test the LetPot integration initialization and setup."""

import asyncio
from collections.abc import Callable
from dataclasses import replace
from unittest.mock import MagicMock, call

from letpot.exceptions import (
    LetPotAuthenticationException,
    LetPotConnectionException,
    LetPotException,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.core import HomeAssistant

from . import setup_integration


@pytest.fixture
def mock_two_devices(mock_client: MagicMock) -> None:
    """Mock an account with two devices."""
    device = mock_client.get_devices.return_value[0]
    mock_client.get_devices.return_value = [
        device,
        replace(device, serial_number="LPH63EFGH"),
    ]


@pytest.mark.freeze_time("2025-01-31 00:00:00")
async def test_load_unload_config_entry(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_client: MagicMock,
    mock_device_client: MagicMock,
) -> None:
    """Test config entry loading/unloading."""
    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    mock_client.refresh_token.assert_not_called()  # Didn't refresh valid token
    mock_client.get_devices.assert_called_once()
    mock_device_client.subscribe.assert_called_once()
    mock_device_client.get_current_status.assert_called_once()
    mock_device_client.unsubscribe.assert_not_called()

    await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED
    mock_device_client.unsubscribe.assert_called_with("LPH63ABCD")


async def test_unload_unsubscribe_exception(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_client: MagicMock,
    mock_device_client: MagicMock,
) -> None:
    """Test unloading fails if unsubscribing fails, as the client stays connected."""
    await setup_integration(hass, mock_config_entry)
    mock_device_client.unsubscribe.side_effect = LetPotConnectionException

    assert not await hass.config_entries.async_unload(mock_config_entry.entry_id)

    assert mock_config_entry.state is ConfigEntryState.FAILED_UNLOAD


@pytest.mark.freeze_time("2025-02-15 00:00:00")
async def test_refresh_authentication_on_load(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_client: MagicMock,
    mock_device_client: MagicMock,
) -> None:
    """Test expired access token refreshed when needed to load config entry."""
    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    mock_client.refresh_token.assert_called_once()

    # Check loading continued as expected after refreshing token
    mock_client.get_devices.assert_called_once()
    mock_device_client.subscribe.assert_called_once()
    mock_device_client.get_current_status.assert_called_once()


@pytest.mark.freeze_time("2025-03-01 00:00:00")
async def test_refresh_token_error_aborts(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_client: MagicMock,
) -> None:
    """Test expired refresh token aborting config entry loading."""
    mock_client.refresh_token.side_effect = LetPotAuthenticationException

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    mock_client.refresh_token.assert_called_once()
    mock_client.get_devices.assert_not_called()


@pytest.mark.parametrize(
    ("exception", "config_entry_state"),
    [
        (LetPotAuthenticationException, ConfigEntryState.SETUP_ERROR),
        (LetPotConnectionException, ConfigEntryState.SETUP_RETRY),
    ],
)
async def test_get_devices_exceptions(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_client: MagicMock,
    mock_device_client: MagicMock,
    exception: Exception,
    config_entry_state: ConfigEntryState,
) -> None:
    """Test config entry errors if an exception is raised when getting devices."""
    mock_client.get_devices.side_effect = exception

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is config_entry_state
    mock_client.get_devices.assert_called_once()
    mock_device_client.subscribe.assert_not_called()


async def test_device_subscribe_authentication_exception(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_client: MagicMock,
    mock_device_client: MagicMock,
) -> None:
    """Test config entry errors if it is not allowed to subscribe to device updates."""
    mock_device_client.subscribe.side_effect = LetPotAuthenticationException

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    mock_device_client.subscribe.assert_called_once()
    mock_device_client.get_current_status.assert_not_called()
    mock_device_client.unsubscribe.assert_called_once()


async def test_device_refresh_exception(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_client: MagicMock,
    mock_device_client: MagicMock,
) -> None:
    """Test config entry errors with retry if getting a device state update fails."""
    mock_device_client.get_current_status.side_effect = LetPotException

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    mock_device_client.get_current_status.assert_called_once()
    mock_device_client.unsubscribe.assert_called_once()


@pytest.mark.usefixtures("mock_two_devices")
@pytest.mark.parametrize(
    ("method", "exception", "config_entry_state"),
    [
        pytest.param(
            "subscribe",
            LetPotAuthenticationException,
            ConfigEntryState.SETUP_ERROR,
            id="subscribe_auth_failed",
        ),
        pytest.param(
            "get_current_status",
            TimeoutError,
            ConfigEntryState.SETUP_RETRY,
            id="refresh_timed_out",
        ),
    ],
)
async def test_failed_setup_unsubscribes_all_devices(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_device_client: MagicMock,
    method: str,
    exception: type[Exception],
    config_entry_state: ConfigEntryState,
) -> None:
    """Test every device is unsubscribed if setup fails for one of them."""
    getattr(mock_device_client, method).side_effect = [None, exception]

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is config_entry_state
    assert mock_device_client.unsubscribe.await_count == 2
    mock_device_client.unsubscribe.assert_has_awaits(
        [call("LPH63ABCD"), call("LPH63EFGH")], any_order=True
    )


@pytest.mark.usefixtures("mock_two_devices")
async def test_failed_setup_prefers_authentication_exception(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_device_client: MagicMock,
) -> None:
    """Test a timeout for one device does not hide failed authentication for another."""
    mock_device_client.subscribe.side_effect = [None, LetPotAuthenticationException]
    mock_device_client.get_current_status.side_effect = TimeoutError

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    assert any(mock_config_entry.async_get_active_flows(hass, {SOURCE_REAUTH}))


@pytest.mark.usefixtures("mock_two_devices")
async def test_failed_setup_waits_for_all_devices(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_device_client: MagicMock,
) -> None:
    """Test a failed setup only unsubscribes once no device is still subscribing."""
    can_subscribe = {"LPH63ABCD": asyncio.Event(), "LPH63EFGH": asyncio.Event()}
    first_failed = asyncio.Event()

    async def subscribe(serial: str, callback: Callable) -> None:
        await can_subscribe[serial].wait()

    async def get_current_status(serial: str) -> None:
        first_failed.set()
        raise LetPotException

    mock_device_client.subscribe.side_effect = subscribe
    mock_device_client.get_current_status.side_effect = get_current_status

    mock_config_entry.add_to_hass(hass)
    setup_task = hass.async_create_task(
        hass.config_entries.async_setup(mock_config_entry.entry_id)
    )

    # The first device fails while the second one is still subscribing
    can_subscribe["LPH63ABCD"].set()
    await first_failed.wait()
    done, _ = await asyncio.wait([setup_task], timeout=0.01)
    assert not done
    mock_device_client.unsubscribe.assert_not_called()

    can_subscribe["LPH63EFGH"].set()
    assert not await setup_task
    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    assert mock_device_client.unsubscribe.await_count == 2
