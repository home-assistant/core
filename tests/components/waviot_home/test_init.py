"""Test the WAVIoT HOME integration setup."""

from unittest.mock import MagicMock

from aiowaviot_home import WaviotApiError, WaviotSessionExpiredError, WaviotTokens
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.waviot_home.const import CONF_JWT, CONF_REFRESH_TOKEN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr


@pytest.mark.usefixtures("mock_account")
async def test_setup_and_unload(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test the entry sets up, registers devices and unloads."""
    mock_config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED
    # The unsupported Aqua meter is skipped: five devices remain.
    assert (
        len(
            dr.async_entries_for_config_entry(
                device_registry, mock_config_entry.entry_id
            )
        )
        == 5
    )

    await hass.config_entries.async_unload(mock_config_entry.entry_id)
    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED


async def test_tokens_are_persisted(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_account_cls: MagicMock,
) -> None:
    """Test rotated tokens are written to the config entry."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)

    on_tokens_updated = mock_account_cls.call_args.args[-1]
    on_tokens_updated(WaviotTokens(jwt="new-jwt", refresh="new-refresh"))

    assert mock_config_entry.data[CONF_JWT] == "new-jwt"
    assert mock_config_entry.data[CONF_REFRESH_TOKEN] == "new-refresh"


@pytest.mark.parametrize(
    ("method", "exception", "state"),
    [
        (
            "async_get_devices",
            WaviotApiError(503, "down"),
            ConfigEntryState.SETUP_RETRY,
        ),
        ("async_get_devices", TimeoutError(), ConfigEntryState.SETUP_RETRY),
        (
            "async_get_devices",
            WaviotSessionExpiredError(),
            ConfigEntryState.SETUP_ERROR,
        ),
        (
            "async_get_statuses",
            WaviotApiError(503, "down"),
            ConfigEntryState.SETUP_RETRY,
        ),
        (
            "async_get_statuses",
            TimeoutError(),
            ConfigEntryState.SETUP_RETRY,
        ),
        (
            "async_get_statuses",
            WaviotSessionExpiredError(),
            ConfigEntryState.SETUP_RETRY,
        ),
    ],
)
async def test_setup_failures(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_account: MagicMock,
    method: str,
    exception: Exception,
    state: ConfigEntryState,
) -> None:
    """Test cloud failures during setup."""
    getattr(mock_account, method).side_effect = exception
    mock_config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_config_entry.entry_id)

    assert mock_config_entry.state is state
