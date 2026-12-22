"""Test the Škoda integration setup."""

import logging
from unittest.mock import AsyncMock

from aiohttp import ClientConnectionError
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from skoda_public_api.api_layer.exceptions import (
    OpenApiAuthenticationError,
    OpenApiBadRequestError,
    OpenApiError,
    OpenApiForbiddenError,
    OpenApiRateLimitError,
    OpenApiResponseValidationError,
    OpenApiServerError,
    OpenApiTimeoutError,
    OpenApiVehicleNotFoundError,
)

from homeassistant.components.skoda.coordinator import UPDATE_INTERVAL
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.core import HomeAssistant

from . import setup_integration
from .conftest import VIN

# The library can put the request URL, and with it the VIN, in its errors.
ERROR_TEXT = f"boom, url='https://example.com/api/v1/vehicles/{VIN}'"


def _connection_error() -> OpenApiError:
    """Return a connection error, wrapped like the library does."""
    err = OpenApiError(ERROR_TEXT)
    err.__cause__ = ClientConnectionError(ERROR_TEXT)
    return err


async def test_setup_and_unload(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_skoda_client: AsyncMock,
) -> None:
    """Test a successful setup and unload of the config entry."""
    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED

    await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED


@pytest.mark.parametrize(
    ("exception", "expected_state", "translation_key", "reason"),
    [
        pytest.param(
            OpenApiAuthenticationError(ERROR_TEXT),
            ConfigEntryState.SETUP_ERROR,
            "invalid_auth",
            "Invalid or expired API key",
            id="auth_failure",
        ),
        pytest.param(
            OpenApiForbiddenError(ERROR_TEXT),
            ConfigEntryState.SETUP_RETRY,
            "access_forbidden",
            "Access to this vehicle is forbidden",
            id="forbidden",
        ),
        pytest.param(
            OpenApiVehicleNotFoundError(ERROR_TEXT),
            ConfigEntryState.SETUP_RETRY,
            "vehicle_not_found",
            "No vehicle found with this VIN",
            id="vehicle_not_found",
        ),
        pytest.param(
            OpenApiRateLimitError(ERROR_TEXT),
            ConfigEntryState.SETUP_RETRY,
            "update_rate_limit_exceeded",
            "Rate limit exceeded or low 12V battery",
            id="rate_limit",
        ),
        pytest.param(
            OpenApiTimeoutError(ERROR_TEXT),
            ConfigEntryState.SETUP_RETRY,
            "update_timeout",
            "The request to the Škoda API timed out",
            id="timeout",
        ),
        pytest.param(
            OpenApiServerError(ERROR_TEXT),
            ConfigEntryState.SETUP_RETRY,
            "cannot_connect",
            "Cannot connect to Škoda servers",
            id="server_error",
        ),
        pytest.param(
            OpenApiServerError(ERROR_TEXT, 504),
            ConfigEntryState.SETUP_RETRY,
            "vehicle_not_responding",
            "The vehicle did not respond in time. Try again later",
            id="vehicle_not_responding",
        ),
        pytest.param(
            OpenApiError(ERROR_TEXT),
            ConfigEntryState.SETUP_RETRY,
            "update_failed",
            "Error communicating with the Škoda API (OpenApiError)",
            id="api_error",
        ),
        pytest.param(
            _connection_error(),
            ConfigEntryState.SETUP_RETRY,
            "update_failed",
            "Error communicating with the Škoda API (ClientConnectionError)",
            id="connection_error",
        ),
        pytest.param(
            OpenApiBadRequestError(ERROR_TEXT),
            ConfigEntryState.SETUP_RETRY,
            "update_failed_status",
            "The Škoda API returned an error with status code 400 (OpenApiBadRequestError)",
            id="bad_request",
        ),
        pytest.param(
            OpenApiResponseValidationError(ERROR_TEXT),
            ConfigEntryState.SETUP_RETRY,
            "invalid_response",
            "The Škoda API returned a response that could not be read",
            id="invalid_response",
        ),
    ],
)
async def test_setup_errors(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_skoda_client: AsyncMock,
    exception: Exception,
    expected_state: ConfigEntryState,
    translation_key: str,
    reason: str,
) -> None:
    """Test errors during the first refresh set the entry state and a reason without the VIN."""
    mock_skoda_client.get_vehicle.side_effect = exception

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is expected_state
    assert mock_config_entry.error_reason_translation_key == translation_key
    assert mock_config_entry.reason == reason


async def test_setup_unexpected_error(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_skoda_client: AsyncMock,
) -> None:
    """Test an unexpected error during the first refresh retries the setup."""
    mock_skoda_client.get_vehicle.side_effect = RuntimeError("boom")

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY


def _skoda_records(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    """Return what the integration logged."""
    return [
        record
        for record in caplog.records
        if record.name.startswith("homeassistant.components.skoda")
    ]


async def test_vin_not_logged(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_skoda_client: AsyncMock,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test the integration logs only the end of the VIN when updates fail and recover."""
    await setup_integration(hass, mock_config_entry)

    assert "[skoda_P511] CAPABILITIES: " in caplog.text

    for side_effect in (OpenApiError(ERROR_TEXT), None):
        mock_skoda_client.get_vehicle.side_effect = side_effect
        freezer.tick(UPDATE_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    records = _skoda_records(caplog)
    messages = [record.getMessage() for record in records]
    assert (
        "Error fetching skoda_P511 data: Error communicating with the Škoda API (OpenApiError)"
        in messages
    )
    assert "Fetching skoda_P511 data recovered" in messages
    assert not [message for message in messages if VIN in message]
    # A traceback would show the error of the library, which can contain the VIN.
    assert not [
        record
        for record in records
        if record.levelno > logging.DEBUG and record.exc_info
    ]


async def test_auth_failure_after_setup_starts_reauth(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_skoda_client: AsyncMock,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a rejected API key on a later update starts reauthentication."""
    await setup_integration(hass, mock_config_entry)

    mock_skoda_client.get_vehicle.side_effect = OpenApiAuthenticationError(ERROR_TEXT)
    freezer.tick(UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert [
        flow["context"]["source"] for flow in hass.config_entries.flow.async_progress()
    ] == [SOURCE_REAUTH]
    assert (
        "Authentication failed while fetching skoda_P511 data: "
        "Invalid or expired API key" in caplog.text
    )
    assert not [
        record for record in _skoda_records(caplog) if VIN in record.getMessage()
    ]
