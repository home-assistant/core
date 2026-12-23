"""Test the Paperless-ngx integration initialization."""

from unittest.mock import AsyncMock

from pypaperless.exceptions import (
    AsnRequestError,
    InitializationError,
    PaperlessConnectionError,
    PaperlessForbiddenError,
    PaperlessInactiveOrDeletedError,
    PaperlessInvalidTokenError,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant

from . import setup_integration


async def test_load_unload_config_entry(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test loading and unloading the integration."""
    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED

    await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_load_config_entry_next_asn_unavailable(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_paperless: AsyncMock,
) -> None:
    """Test integration setup succeeds when the initial ASN request fails."""
    mock_paperless.documents.get_next_asn.side_effect = AsnRequestError

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert (
        hass.states.get("sensor.paperless_ngx_next_archive_serial_number").state
        == STATE_UNAVAILABLE
    )


async def test_load_config_status_forbidden(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_paperless: AsyncMock,
) -> None:
    """Test loading and unloading the integration."""
    mock_paperless.status.side_effect = PaperlessForbiddenError

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED

    await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED


@pytest.mark.parametrize(
    ("side_effect", "expected_state", "expected_error_key"),
    [
        (PaperlessConnectionError(), ConfigEntryState.SETUP_RETRY, "cannot_connect"),
        (PaperlessInvalidTokenError(), ConfigEntryState.SETUP_ERROR, "invalid_api_key"),
        (
            PaperlessInactiveOrDeletedError(),
            ConfigEntryState.SETUP_ERROR,
            "user_inactive_or_deleted",
        ),
        (PaperlessForbiddenError(), ConfigEntryState.SETUP_ERROR, "forbidden"),
        (InitializationError(), ConfigEntryState.SETUP_RETRY, "cannot_connect"),
    ],
)
async def test_setup_config_error_handling(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_paperless: AsyncMock,
    side_effect: Exception,
    expected_state: ConfigEntryState,
    expected_error_key: str,
) -> None:
    """Test all initialization error paths during setup."""
    mock_paperless.initialize.side_effect = side_effect

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is expected_state
    assert mock_config_entry.error_reason_translation_key == expected_error_key
