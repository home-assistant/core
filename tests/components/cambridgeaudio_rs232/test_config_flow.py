"""Tests for the Cambridge Audio RS-232 config flow."""

from unittest.mock import AsyncMock, patch

import pytest

from homeassistant.components.cambridgeaudio_rs232.const import DOMAIN
from homeassistant.config_entries import SOURCE_USER
from homeassistant.const import CONF_DEVICE
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from tests.common import MockConfigEntry

from . import MOCK_DEVICE


async def test_user_form_creates_entry(
    hass: HomeAssistant, mock_setup_entry: AsyncMock
) -> None:
    """A successful connection creates a config entry."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    mock_receiver = AsyncMock()
    mock_receiver.connected = True
    with patch(
        "homeassistant.components.cambridgeaudio_rs232.config_flow.AzurReceiver",
        return_value=mock_receiver,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_DEVICE: MOCK_DEVICE}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Cambridge Audio Azur 640R"
    assert result["data"] == {CONF_DEVICE: MOCK_DEVICE}
    assert mock_receiver.connect.await_count == 1
    assert mock_receiver.disconnect.await_count == 1
    assert len(mock_setup_entry.mock_calls) == 1


@pytest.mark.parametrize(
    ("side_effect", "expected_error"),
    [
        (ValueError, "cannot_connect"),
        (ConnectionError, "cannot_connect"),
        (OSError, "cannot_connect"),
        (RuntimeError, "unknown"),
    ],
)
async def test_user_form_error(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
    side_effect: type[Exception],
    expected_error: str,
) -> None:
    """A connection failure is surfaced as a form error, and is retryable."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    mock_receiver = AsyncMock()
    mock_receiver.connected = False
    mock_receiver.connect.side_effect = side_effect
    with patch(
        "homeassistant.components.cambridgeaudio_rs232.config_flow.AzurReceiver",
        return_value=mock_receiver,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_DEVICE: MOCK_DEVICE}
        )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": expected_error}

    mock_receiver.connect.side_effect = None
    mock_receiver.connected = True
    with patch(
        "homeassistant.components.cambridgeaudio_rs232.config_flow.AzurReceiver",
        return_value=mock_receiver,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_DEVICE: MOCK_DEVICE}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_user_duplicate_device_aborts(
    hass: HomeAssistant, mock_setup_entry: AsyncMock
) -> None:
    """Configuring the same device twice aborts the second flow."""
    MockConfigEntry(
        domain=DOMAIN, data={CONF_DEVICE: MOCK_DEVICE}
    ).add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    mock_receiver = AsyncMock()
    mock_receiver.connected = True
    with patch(
        "homeassistant.components.cambridgeaudio_rs232.config_flow.AzurReceiver",
        return_value=mock_receiver,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_DEVICE: MOCK_DEVICE}
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
